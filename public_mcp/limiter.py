"""Isolated operational counters, not analytics. All admission attempts count."""

from dataclasses import dataclass
import hashlib
import hmac
import ipaddress
import os
import secrets
import time

# The per-peer abuse key is HMAC-SHA256(secret salt, "minute:canonical-ip").
# Without the secret, a stored key cannot be reversed by enumerating the
# IPv4 space. A missing or short salt fails closed, like a missing table.
MIN_SALT_LENGTH = 32
RATE_LIMIT_TTL_SECONDS = 172_800
CONTACT_REPLAY_WINDOW_SECONDS = 86_400
CONTACT_IDEMPOTENCY_TTL_SECONDS = 172_800
CONTACT_LEASE_SECONDS = 15

STATE_PENDING = "PENDING"
STATE_DELIVERED = "DELIVERED"
STATE_RETRYABLE = "RETRYABLE"
STATE_AMBIGUOUS = "AMBIGUOUS"
STATE_FAILED = "FAILED"
_VALID_CONTACT_STATES = frozenset(
    {STATE_PENDING, STATE_DELIVERED, STATE_RETRYABLE, STATE_AMBIGUOUS, STATE_FAILED}
)

_salt_cache = {}
_dynamodb_cache = None


@dataclass(frozen=True)
class ContactReservation:
    decision: str
    idem_pk: str | None
    error_code: str | None
    attempt_token: str | None = None
    lease_until: int | None = None


def normalize_peer(source_ip):
    """Canonicalize IPv4 peers to /32 and IPv6 peers to their /64 network prefix."""
    if not isinstance(source_ip, str) or not source_ip:
        raise ValueError("invalid source ip")
    address = ipaddress.ip_address(source_ip)
    if address.version == 6:
        return str(ipaddress.ip_network(f"{address}/64", strict=False))
    return address.compressed


def _peer_salt(ssm=None):
    direct = os.environ.get("RATE_LIMIT_IP_SALT")
    if direct is not None:
        return direct.encode() if len(direct) >= MIN_SALT_LENGTH else None
    name = os.environ.get("RATE_LIMIT_IP_SALT_PARAMETER")
    if not name:
        return None
    if name not in _salt_cache:
        if ssm is None:
            import boto3
            from botocore.config import Config

            ssm = boto3.client(
                "ssm",
                config=Config(
                    connect_timeout=1, read_timeout=1, retries={"total_max_attempts": 1}
                ),
            )
        value = ssm.get_parameter(Name=name, WithDecryption=True)["Parameter"]["Value"]
        if not isinstance(value, str) or len(value) < MIN_SALT_LENGTH:
            return None
        _salt_cache[name] = value.encode()
    return _salt_cache[name]


def peer_key(salt, minute, peer):
    return hmac.new(salt, f"{minute}:{peer}".encode(), hashlib.sha256).hexdigest()


def contact_peer_key(salt, day, peer):
    return hmac.new(salt, f"contact:{day}:{peer}".encode(), hashlib.sha256).hexdigest()


def contact_idempotency_key(salt, peer_bucket, email, topic, name, message):
    """Derive a day-independent privacy-safe deterministic idempotency PK."""
    norm_email = email.strip().lower()
    norm_topic = topic.strip().lower()
    norm_name = name.strip()
    norm_message = message.strip()
    payload = (
        f"{peer_bucket}\x1f{norm_email}\x1f{norm_topic}\x1f{norm_name}\x1f{norm_message}"
    ).encode()
    digest = hmac.new(salt, payload, hashlib.sha256).hexdigest()
    return f"contact:idem:{digest}"


def _is_botocore_client(client):
    module = type(client).__module__
    return module.startswith(("botocore.", "boto3.")) or hasattr(
        client, "_service_model"
    )


def _cancellation_reasons(exc):
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        code = (response.get("Error") or {}).get("Code")
        if code == "TransactionCanceledException":
            reasons = response.get("CancellationReasons")
            return reasons if isinstance(reasons, list) else []
    if type(exc).__name__ == "TransactionCanceledException":
        reasons = getattr(exc, "cancellation_reasons", None)
        return reasons if isinstance(reasons, list) else []
    return None


def _is_conditional_check_failed(exc):
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        code = (response.get("Error") or {}).get("Code")
        if code == "ConditionalCheckFailedException":
            return True
    if type(exc).__name__ == "ConditionalCheckFailedException":
        return True
    reasons = _cancellation_reasons(exc)
    if reasons:
        codes = [
            (item.get("Code") if isinstance(item, dict) else None) for item in reasons
        ]
        if "ConditionalCheckFailed" in codes and all(
            code in (None, "None", "ConditionalCheckFailed") for code in codes
        ):
            return True
    return False


def _counter_update(table, key, ttl, maximum):
    return {
        "TableName": table,
        "Key": {"pk": {"S": key}},
        "UpdateExpression": "SET expires_at = :ttl ADD attempts :one",
        "ConditionExpression": "attribute_not_exists(attempts) OR attempts < :maximum",
        "ExpressionAttributeValues": {
            ":ttl": {"N": str(ttl)},
            ":one": {"N": "1"},
            ":maximum": {"N": str(maximum)},
        },
    }


def _write_buckets(client, updates):
    if hasattr(client, "transact_write_items"):
        client.transact_write_items(
            TransactItems=[{"Update": item} for item in updates]
        )
        return
    if _is_botocore_client(client):
        raise RuntimeError("dynamodb client lacks transact_write_items")
    # Strictly test-only sequential fallback for minimal update_item-only unit-test doubles.
    for item in updates:
        client.update_item(**item)


def _dynamodb_client(client):
    if client is not None:
        return client
    global _dynamodb_cache
    if _dynamodb_cache is None:
        import boto3
        from botocore.config import Config

        _dynamodb_cache = boto3.client(
            "dynamodb",
            config=Config(
                connect_timeout=1, read_timeout=1, retries={"total_max_attempts": 1}
            ),
        )
    return _dynamodb_cache


def admit(event, client=None, now=None, ssm=None):
    table = os.environ.get("RATE_LIMIT_TABLE")
    if not table:
        return False
    peer = event.get("requestContext", {}).get("http", {}).get("sourceIp")
    try:
        peer = normalize_peer(peer)
    except ValueError:
        return False
    moment = int(time.time() if now is None else now)
    minute, day = moment // 60, moment // 86400
    ttl = moment + RATE_LIMIT_TTL_SECONDS
    try:
        salt = _peer_salt(ssm)
        if salt is None:
            return False
        buckets = [
            (
                f"peer:{minute}:{peer_key(salt, minute, peer)}",
                "RATE_LIMIT_PER_IP_MINUTE",
                "20",
            ),
            (f"minute:{minute}", "RATE_LIMIT_GLOBAL_MINUTE", "120"),
            (f"day:{day}", "RATE_LIMIT_GLOBAL_DAY", "10000"),
        ]
        updates = []
        for key, setting, default in buckets:
            maximum = int(os.environ.get(setting, default))
            if maximum < 1:
                return False
            updates.append(_counter_update(table, key, ttl, maximum))
        client = _dynamodb_client(client)
        _write_buckets(client, updates)
        return True
    except Exception:  # noqa: BLE001 - privacy boundary: never emit raw input or exceptions
        return False


def admit_contact(source_ip, client=None, now=None, ssm=None):
    """Enforce dedicated per-IP/day and global/day quotas for send_contact_message.

    Returns (True, None) when admitted, (False, 'contact_rate_limited') when
    a daily quota is exhausted, or (False, 'contact_unavailable') when
    configuration, source IP, salt, or DynamoDB fails closed.
    """
    table = os.environ.get("RATE_LIMIT_TABLE")
    if not table:
        return False, "contact_unavailable"
    try:
        peer = normalize_peer(source_ip)
    except ValueError:
        return False, "contact_unavailable"
    moment = int(time.time() if now is None else now)
    day = moment // 86400
    ttl = moment + RATE_LIMIT_TTL_SECONDS
    try:
        salt = _peer_salt(ssm)
        if salt is None:
            return False, "contact_unavailable"
        per_ip_max = int(os.environ.get("CONTACT_LIMIT_PER_IP_DAY", "2"))
        global_max = int(os.environ.get("CONTACT_LIMIT_GLOBAL_DAY", "15"))
        if per_ip_max < 1 or global_max < 1:
            return False, "contact_rate_limited"
        updates = [
            _counter_update(
                table,
                f"contact:peer:{day}:{contact_peer_key(salt, day, peer)}",
                ttl,
                per_ip_max,
            ),
            _counter_update(table, f"contact:day:{day}", ttl, global_max),
        ]
        client = _dynamodb_client(client)
        _write_buckets(client, updates)
        return True, None
    except Exception as exc:  # noqa: BLE001 - privacy boundary: never emit raw input or exceptions
        if _is_conditional_check_failed(exc):
            return False, "contact_rate_limited"
        return False, "contact_unavailable"


def _resolve_existing_contact_reservation(
    client, table, idem_pk, moment, lease_until, attempt_token
):
    """Inspect or reclaim an active-window contact receipt using UpdateItem only."""
    # 1. Reclaim RETRYABLE or an expired PENDING lease within the 24h replay window
    # without consuming a new quota slot, rotating the fencing attempt_token.
    try:
        client.update_item(
            TableName=table,
            Key={"pk": {"S": idem_pk}},
            UpdateExpression=(
                "SET #state = :pending, attempt_token = :token, lease_until = :lease"
            ),
            ConditionExpression=(
                "replay_until > :now AND "
                "(#state = :retryable OR (#state = :pending AND lease_until <= :now))"
            ),
            ExpressionAttributeNames={"#state": "state"},
            ExpressionAttributeValues={
                ":pending": {"S": STATE_PENDING},
                ":retryable": {"S": STATE_RETRYABLE},
                ":token": {"S": attempt_token},
                ":lease": {"N": str(lease_until)},
                ":now": {"N": str(moment)},
            },
        )
        return ContactReservation(
            "send",
            idem_pk,
            None,
            attempt_token=attempt_token,
            lease_until=lease_until,
        )
    except Exception as exc:
        if not _is_conditional_check_failed(exc):
            return ContactReservation("rejected", None, "contact_unavailable")

    # 2. Check DELIVERED within the 24h replay window for deterministic replay.
    try:
        client.update_item(
            TableName=table,
            Key={"pk": {"S": idem_pk}},
            UpdateExpression="SET #state = :delivered",
            ConditionExpression="replay_until > :now AND #state = :delivered",
            ExpressionAttributeNames={"#state": "state"},
            ExpressionAttributeValues={
                ":delivered": {"S": STATE_DELIVERED},
                ":now": {"N": str(moment)},
            },
        )
        return ContactReservation("replayed", idem_pk, None)
    except Exception as exc:
        if not _is_conditional_check_failed(exc):
            return ContactReservation("rejected", None, "contact_unavailable")

    # 3. Check AMBIGUOUS within the 24h replay window (never re-send without dedup).
    try:
        client.update_item(
            TableName=table,
            Key={"pk": {"S": idem_pk}},
            UpdateExpression="SET #state = :ambiguous",
            ConditionExpression="replay_until > :now AND #state = :ambiguous",
            ExpressionAttributeNames={"#state": "state"},
            ExpressionAttributeValues={
                ":ambiguous": {"S": STATE_AMBIGUOUS},
                ":now": {"N": str(moment)},
            },
        )
        return ContactReservation("ambiguous", idem_pk, "contact_delivery_failed")
    except Exception as exc:
        if not _is_conditional_check_failed(exc):
            return ContactReservation("rejected", None, "contact_unavailable")

    # 4. Check active PENDING lease from a concurrent duplicate call.
    try:
        client.update_item(
            TableName=table,
            Key={"pk": {"S": idem_pk}},
            UpdateExpression="SET #state = :pending",
            ConditionExpression=(
                "replay_until > :now AND #state = :pending AND lease_until > :now"
            ),
            ExpressionAttributeNames={"#state": "state"},
            ExpressionAttributeValues={
                ":pending": {"S": STATE_PENDING},
                ":now": {"N": str(moment)},
            },
        )
        return ContactReservation("in_progress", idem_pk, "contact_unavailable")
    except Exception as exc:
        if not _is_conditional_check_failed(exc):
            return ContactReservation("rejected", None, "contact_unavailable")

    # 5. Check terminal non-retryable FAILED state within the 24h replay window.
    try:
        client.update_item(
            TableName=table,
            Key={"pk": {"S": idem_pk}},
            UpdateExpression="SET #state = :failed",
            ConditionExpression="replay_until > :now AND #state = :failed",
            ExpressionAttributeNames={"#state": "state"},
            ExpressionAttributeValues={
                ":failed": {"S": STATE_FAILED},
                ":now": {"N": str(moment)},
            },
        )
        return ContactReservation("failed", idem_pk, "contact_delivery_failed")
    except Exception as exc:
        if not _is_conditional_check_failed(exc):
            return ContactReservation("rejected", None, "contact_unavailable")

    return ContactReservation("missing", idem_pk, None)


def reserve_contact_delivery(
    source_ip,
    *,
    email,
    topic,
    name,
    message,
    client=None,
    now=None,
    ssm=None,
    lease_seconds=CONTACT_LEASE_SECONDS,
):
    """Atomically reserve an idempotent contact delivery slot and daily quota.

    Uses a 24-hour logical replay window (`replay_until = created_at + 86_400`)
    decoupled from the 48-hour physical DynamoDB TTL (`expires_at = created_at + 172_800`)
    and a per-reservation fencing token (`attempt_token`).

    Returns ContactReservation(decision, idem_pk, error_code, attempt_token, lease_until).
    """
    table = os.environ.get("RATE_LIMIT_TABLE")
    if not table:
        return ContactReservation("rejected", None, "contact_unavailable")
    try:
        peer = normalize_peer(source_ip)
    except ValueError:
        return ContactReservation("rejected", None, "contact_unavailable")
    moment = int(time.time() if now is None else now)
    day = moment // 86400
    counter_ttl = moment + RATE_LIMIT_TTL_SECONDS
    replay_until = moment + CONTACT_REPLAY_WINDOW_SECONDS
    idem_ttl = moment + CONTACT_IDEMPOTENCY_TTL_SECONDS
    lease_until = moment + max(1, int(lease_seconds))
    attempt_token = secrets.token_hex(16)
    try:
        salt = _peer_salt(ssm)
        if salt is None:
            return ContactReservation("rejected", None, "contact_unavailable")
        per_ip_max = int(os.environ.get("CONTACT_LIMIT_PER_IP_DAY", "2"))
        global_max = int(os.environ.get("CONTACT_LIMIT_GLOBAL_DAY", "15"))
        if per_ip_max < 1 or global_max < 1:
            return ContactReservation("rejected", None, "contact_rate_limited")

        idem_pk = contact_idempotency_key(salt, peer, email, topic, name, message)
        idem_create = {
            "TableName": table,
            "Key": {"pk": {"S": idem_pk}},
            "UpdateExpression": (
                "SET #state = :pending, attempt_token = :token, "
                "created_at = :now, replay_until = :replay_until, "
                "lease_until = :lease, expires_at = :ttl"
            ),
            "ConditionExpression": "attribute_not_exists(pk) OR replay_until <= :now",
            "ExpressionAttributeNames": {"#state": "state"},
            "ExpressionAttributeValues": {
                ":pending": {"S": STATE_PENDING},
                ":token": {"S": attempt_token},
                ":now": {"N": str(moment)},
                ":replay_until": {"N": str(replay_until)},
                ":lease": {"N": str(lease_until)},
                ":ttl": {"N": str(idem_ttl)},
            },
        }
        peer_inc = _counter_update(
            table,
            f"contact:peer:{day}:{contact_peer_key(salt, day, peer)}",
            counter_ttl,
            per_ip_max,
        )
        day_inc = _counter_update(table, f"contact:day:{day}", counter_ttl, global_max)
        client = _dynamodb_client(client)

        if hasattr(client, "transact_write_items"):
            try:
                client.transact_write_items(
                    TransactItems=[
                        {"Update": idem_create},
                        {"Update": peer_inc},
                        {"Update": day_inc},
                    ]
                )
                return ContactReservation(
                    "send",
                    idem_pk,
                    None,
                    attempt_token=attempt_token,
                    lease_until=lease_until,
                )
            except Exception as exc:
                reasons = _cancellation_reasons(exc)
                if reasons is None:
                    return ContactReservation("rejected", None, "contact_unavailable")
                # Check item 0 (idempotency record) FIRST so retries of an
                # active-window receipt work even if daily quota is already full.
                if (
                    len(reasons) >= 1
                    and isinstance(reasons[0], dict)
                    and reasons[0].get("Code") == "ConditionalCheckFailed"
                ):
                    resolved = _resolve_existing_contact_reservation(
                        client, table, idem_pk, moment, lease_until, attempt_token
                    )
                    if resolved.decision == "missing":
                        return ContactReservation(
                            "rejected", None, "contact_unavailable"
                        )
                    return resolved
                if _is_conditional_check_failed(exc):
                    return ContactReservation("rejected", None, "contact_rate_limited")
                return ContactReservation("rejected", None, "contact_unavailable")

        if _is_botocore_client(client):
            return ContactReservation("rejected", None, "contact_unavailable")

        # Strictly test-only update_item fallback for minimal unit-test doubles.
        # Real botocore clients fail closed above when transact_write_items is absent.
        resolved = _resolve_existing_contact_reservation(
            client, table, idem_pk, moment, lease_until, attempt_token
        )
        if resolved.decision != "missing":
            return resolved

        for bucket in (peer_inc, day_inc):
            client.update_item(**bucket)
        try:
            client.update_item(**idem_create)
            return ContactReservation(
                "send",
                idem_pk,
                None,
                attempt_token=attempt_token,
                lease_until=lease_until,
            )
        except Exception as exc:
            if _is_conditional_check_failed(exc):
                resolved = _resolve_existing_contact_reservation(
                    client, table, idem_pk, moment, lease_until, attempt_token
                )
                if resolved.decision != "missing":
                    return resolved
            return ContactReservation("rejected", None, "contact_unavailable")
    except Exception as exc:
        # Privacy boundary: never emit raw input or exceptions.
        if _is_conditional_check_failed(exc):
            return ContactReservation("rejected", None, "contact_rate_limited")
        return ContactReservation("rejected", None, "contact_unavailable")


def complete_contact_delivery(idem_pk, state, *, attempt_token, client=None, now=None):
    """Persist final delivery state fenced by attempt_token and PENDING state."""
    if not idem_pk or not attempt_token or state not in _VALID_CONTACT_STATES:
        return False
    table = os.environ.get("RATE_LIMIT_TABLE")
    if not table:
        return False
    try:
        client = _dynamodb_client(client)
        params = {
            "TableName": table,
            "Key": {"pk": {"S": idem_pk}},
            "UpdateExpression": "SET #state = :state, lease_until = :zero",
            "ConditionExpression": "attempt_token = :token AND #state = :pending",
            "ExpressionAttributeNames": {"#state": "state"},
            "ExpressionAttributeValues": {
                ":state": {"S": state},
                ":zero": {"N": "0"},
                ":token": {"S": attempt_token},
                ":pending": {"S": STATE_PENDING},
            },
        }
        client.update_item(**params)
        return True
    except Exception:
        # Privacy boundary: never emit raw input or exceptions.
        return False


_REAL_ADMIT_CONTACT = admit_contact
_REAL_RESERVE_CONTACT_DELIVERY = reserve_contact_delivery
