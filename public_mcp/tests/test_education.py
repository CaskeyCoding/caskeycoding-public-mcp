"""PUBMCP-25: standard-math educational tools.

Reference values come from John C. Hull, Options, Futures, and Other
Derivatives, 10th ed. (Pearson, 2018): the chapter 15 Black-Scholes-Merton
example (S0=42, K=40, r=0.10, sigma=0.20, T=0.5: d1=0.7693, d2=0.6278, call
4.76, put 0.81) and the chapter 19 Greek-letters example (S0=49, K=50, r=0.05,
sigma=0.20, T=20/52: call 2.40, delta 0.522, gamma 0.066, vega 12.1 per unit
vol, theta -4.31 per year, rho 8.91 per unit rate). Tolerances match the
printed digits. Formula-independent checks (put-call parity, finite
differences, the GBM median) do not depend on recalled values.

The seven educational tools are released in live REGISTRY (v1.3.0), so tests
exercise them directly through PublicServer(Corpus.load()) using the exact
validation, contract, telemetry and standard-failure path served in production.
"""

import ast
import asyncio
import decimal
import io
import itertools
import json
import logging
import math
import random
import sys
import time
import unittest
from pathlib import Path
from typing import ClassVar

from public_mcp import build, education, usage_report
from public_mcp.content import Corpus
from public_mcp.registry import (
    IMPLEMENTED_UNRELEASED,
    INVENTORY,
    REGISTRY,
    VERSION,
    generated_catalog,
)
from public_mcp.server import PublicServer

NEW_TOOLS = (
    "list_equations",
    "get_equation",
    "calculate_option_greeks",
    "simulate_drawdowns",
    "calculate_implied_volatility",
    "calculate_bootstrap_ci",
    "calculate_shannon_entropy",
)
HULL_15 = {
    "spot": 42.0,
    "strike": 40.0,
    "rate": 0.1,
    "volatility": 0.2,
    "time_years": 0.5,
}
HULL_19 = {
    "option_type": "call",
    "spot": 49.0,
    "strike": 50.0,
    "rate": 0.05,
    "volatility": 0.2,
    "time_years": 20 / 52,
}


def live_server():
    return PublicServer(Corpus.load())


def call(name, arguments):
    return asyncio.run(live_server().call_tool(name, arguments))


def ok(name, arguments):
    result = call(name, arguments)
    assert not result.is_error, (name, arguments)
    assert result.structured_content["status"] == "ok"
    return result.structured_content


def assert_standard_failure(test, name, arguments):
    result = call(name, arguments)
    test.assertTrue(result.is_error, (name, arguments))
    content = result.structured_content
    test.assertEqual(content["status"], "failed")
    test.assertEqual(
        content["data"], {"error": "Invalid request or content unavailable"}
    )
    test.assertEqual(content["sources"], [])


def bs(**kwargs):
    return education.black_scholes(**{"dividend_yield": 0.0, **kwargs})


class OptionGreeksReferenceTests(unittest.TestCase):
    def test_hull_chapter_15_price_example(self):
        call_data = ok("calculate_option_greeks", {"option_type": "call", **HULL_15})[
            "data"
        ]
        put_data = ok("calculate_option_greeks", {"option_type": "put", **HULL_15})[
            "data"
        ]
        self.assertAlmostEqual(call_data["d1"], 0.7693, delta=5e-5)
        self.assertAlmostEqual(call_data["d2"], 0.6278, delta=5e-5)
        self.assertAlmostEqual(call_data["price"], 4.76, delta=0.005)
        self.assertAlmostEqual(put_data["price"], 0.81, delta=0.005)
        self.assertEqual(call_data["mode"], "modeled")
        self.assertEqual(call_data["inputs"]["dividend_yield"], 0.0)

    def test_hull_chapter_19_greek_letters_example(self):
        data = ok("calculate_option_greeks", HULL_19)["data"]
        self.assertAlmostEqual(data["price"], 2.40, delta=0.005)
        self.assertAlmostEqual(data["delta"], 0.522, delta=0.0005)
        self.assertAlmostEqual(data["gamma"], 0.066, delta=0.0005)
        self.assertAlmostEqual(data["vega_per_unit_vol"], 12.1, delta=0.05)
        self.assertAlmostEqual(data["theta_per_year"], -4.31, delta=0.005)
        self.assertAlmostEqual(data["rho_per_unit_rate"], 8.91, delta=0.005)
        # Unit conventions are exact rescalings.
        self.assertAlmostEqual(
            data["vega_per_vol_point"], data["vega_per_unit_vol"] / 100
        )
        self.assertAlmostEqual(
            data["theta_per_calendar_day"], data["theta_per_year"] / 365
        )
        self.assertAlmostEqual(
            data["rho_per_percent_point"], data["rho_per_unit_rate"] / 100
        )

    def test_put_call_parity_with_dividend_yield(self):
        for spot, strike, rate, vol, years, q in [
            (42, 40, 0.1, 0.2, 0.5, 0.0),
            (100, 120, 0.03, 0.45, 2.0, 0.02),
            (10, 5, -0.01, 1.2, 0.05, 0.1),
        ]:
            args = {
                "spot": spot,
                "strike": strike,
                "rate": rate,
                "volatility": vol,
                "time_years": years,
                "dividend_yield": q,
            }
            c = education.black_scholes("call", **args)
            p = education.black_scholes("put", **args)
            parity = spot * math.exp(-q * years) - strike * math.exp(-rate * years)
            self.assertAlmostEqual(c["price"] - p["price"], parity, places=9)
            self.assertAlmostEqual(
                c["delta"] - p["delta"], math.exp(-q * years), places=12
            )

    def test_greeks_match_central_finite_differences(self):
        base = {
            "spot": 100.0,
            "strike": 95.0,
            "rate": 0.04,
            "volatility": 0.3,
            "time_years": 0.75,
            "dividend_yield": 0.015,
        }
        for option_type in ("call", "put"):
            g = education.black_scholes(option_type, **base)

            def price(option_type=option_type, **change):
                return education.black_scholes(option_type, **{**base, **change})[
                    "price"
                ]

            h = 1e-4
            s = base["spot"]
            self.assertAlmostEqual(
                g["delta"], (price(spot=s + h) - price(spot=s - h)) / (2 * h), places=6
            )
            self.assertAlmostEqual(
                g["gamma"],
                (price(spot=s + h) - 2 * price(spot=s) + price(spot=s - h)) / (h * h),
                places=3,
            )
            v = base["volatility"]
            self.assertAlmostEqual(
                g["vega"],
                (price(volatility=v + h) - price(volatility=v - h)) / (2 * h),
                places=5,
            )
            r = base["rate"]
            self.assertAlmostEqual(
                g["rho"], (price(rate=r + h) - price(rate=r - h)) / (2 * h), places=5
            )
            t = base["time_years"]
            # Theta is value change per year of passing time, so minus d(value)/d(T).
            self.assertAlmostEqual(
                g["theta"],
                -(price(time_years=t + h) - price(time_years=t - h)) / (2 * h),
                places=5,
            )

    def test_extreme_valid_inputs_stay_finite(self):
        for option_type in ("call", "put"):
            for args in (
                {
                    "spot": 1_000_000,
                    "strike": 0.01,
                    "rate": 0.25,
                    "volatility": 3.0,
                    "time_years": 30,
                },
                {
                    "spot": 0.01,
                    "strike": 1_000_000,
                    "rate": -0.05,
                    "volatility": 0.01,
                    "time_years": 0.001,
                },
            ):
                data = ok(
                    "calculate_option_greeks", {"option_type": option_type, **args}
                )["data"]
                for key, value in data.items():
                    if isinstance(value, float):
                        self.assertTrue(math.isfinite(value), key)


# The schema admits spot and strike in (0, 1,000,000], so the smallest
# positive float is an admitted input. These cases cover the rate,
# volatility, time and dividend extremes at each moneyness corner.
TINY = 5e-324
SPOT_MAX = 1_000_000.0
PARAMETER_CORNERS = tuple(
    {"rate": r, "volatility": v, "time_years": t, "dividend_yield": q}
    for r, v, t, q in itertools.product(
        (-0.05, 0.25), (0.01, 3.0), (0.001, 30.0), (0.0, 0.2)
    )
)


def finite_floats(test, data):
    for key, value in data.items():
        if isinstance(value, float):
            test.assertTrue(math.isfinite(value), key)


MAX_FLOAT = decimal.Decimal(sys.float_info.max)
PI = decimal.Decimal("3.14159265358979323846264338327950288419716939937510")


def decimal_pdf_greeks(
    option_type, spot, strike, rate, volatility, time_years, dividend_yield=0.0
):
    """d1, d2, gamma and vega (Hull ch. 15 and 19) in 50-digit decimal."""
    with decimal.localcontext() as ctx:
        ctx.prec = 50
        s, k, r, v, t, q = (
            decimal.Decimal(x)
            for x in (spot, strike, rate, volatility, time_years, dividend_yield)
        )
        root_t = t.sqrt()
        d1 = (s.ln() - k.ln() + (r - q + v * v / 2) * t) / (v * root_t)
        pdf = (-q * t).exp() * (-(d1 * d1) / 2).exp() / (2 * PI).sqrt()
        return {
            "d1": d1,
            "d2": d1 - v * root_t,
            "gamma": pdf / (s * v * root_t),
            "vega": s * pdf * root_t,
        }


class OptionGreeksCornerTests(unittest.TestCase):
    def test_extreme_moneyness_corners_return_analytic_limits(self):
        # ln(S/K) is finite at every admitted pair even where S/K is not, so
        # these inputs have well-defined values: a deep in-the-money option is
        # worth its discounted intrinsic value with delta +/- exp(-qT), and a
        # deep out-of-the-money option is worth 0 with delta 0.
        for spot, strike in (
            (SPOT_MAX, TINY),
            (SPOT_MAX, 1e-303),
            (1.0, TINY),
            (TINY, SPOT_MAX),
            (1e-303, SPOT_MAX),
        ):
            for option_type in ("call", "put"):
                for corner in PARAMETER_CORNERS:
                    args = {
                        "option_type": option_type,
                        "spot": spot,
                        "strike": strike,
                        **corner,
                    }
                    with self.subTest(**args):
                        data = ok("calculate_option_greeks", args)["data"]
                        finite_floats(self, data)
                        t = corner["time_years"]
                        disc_q = math.exp(-corner["dividend_yield"] * t)
                        disc_r = math.exp(-corner["rate"] * t)
                        intrinsic = spot * disc_q - strike * disc_r
                        in_the_money = (spot > strike) == (option_type == "call")
                        sign = 1.0 if option_type == "call" else -1.0
                        if in_the_money:
                            want_price, want_delta = sign * intrinsic, sign * disc_q
                        else:
                            want_price, want_delta = 0.0, 0.0
                        self.assertTrue(
                            math.isclose(
                                data["price"], want_price, rel_tol=1e-9, abs_tol=1e-9
                            ),
                            (data["price"], want_price),
                        )
                        self.assertTrue(
                            math.isclose(
                                data["delta"], want_delta, rel_tol=1e-9, abs_tol=1e-12
                            ),
                            (data["delta"], want_delta),
                        )
                        # Gamma is phi(d1) / (S sigma sqrt(T)): it can stay
                        # large when S itself is near 1e-303, so only its
                        # sign and finiteness are fixed here.
                        self.assertGreaterEqual(data["gamma"], 0.0)
                        self.assertTrue(
                            math.isclose(data["vega_per_unit_vol"], 0.0, abs_tol=1e-9),
                            data["vega_per_unit_vol"],
                        )

    def test_gamma_beyond_float_range_is_the_standard_failure(self):
        # At the money with spot = strike = 5e-324, the true gamma
        # (about 0.4 / (S sigma sqrt(T))) exceeds the largest float. It is
        # reported as the standard failure, never as inf in a success body.
        args = {
            "option_type": "call",
            "spot": TINY,
            "strike": TINY,
            "rate": 0.05,
            "volatility": 0.2,
            "time_years": 1.0,
        }
        self.assertEqual(bs(**args)["gamma"], math.inf)
        assert_standard_failure(self, "calculate_option_greeks", args)

    def test_pdf_greeks_match_a_high_precision_reference(self):
        # d1, d2, gamma and vega against a 50-digit decimal evaluation of the
        # same textbook formulas. Tiny spots and strikes (down to 5e-324) and
        # deep moneyness push phi(d1) below the float range, where dividing a
        # rounded density by a tiny spot used to misstate gamma.
        spots = (TINY, 1e-322, 1.1e-320, 4.5e-310, 1e-305, 1e-300, 1.0, SPOT_MAX)
        strikes = (TINY, 1.12449e-320, 1.13536e-320, 4.49763e-307, 1e-300, 1.0)
        corners = (
            {"rate": 0.0, "volatility": 0.2, "time_years": 1.0},
            {"rate": 0.0, "volatility": 1.0, "time_years": 1.0},
            *PARAMETER_CORNERS,
        )
        for spot, strike, corner in itertools.product(spots, strikes, corners):
            args = {"option_type": "call", "spot": spot, "strike": strike, **corner}
            with self.subTest(**args):
                want = decimal_pdf_greeks(**args)
                if want["gamma"] > MAX_FLOAT:
                    assert_standard_failure(self, "calculate_option_greeks", args)
                    continue
                data = ok("calculate_option_greeks", args)["data"]
                for key, field in (
                    ("d1", "d1"),
                    ("d2", "d2"),
                    ("gamma", "gamma"),
                    ("vega", "vega_per_unit_vol"),
                ):
                    self.assertTrue(
                        math.isclose(
                            data[field], float(want[key]), rel_tol=1e-9, abs_tol=1e-320
                        ),
                        (field, data[field], float(want[key])),
                    )

    def test_price_never_below_its_no_arbitrage_bound(self):
        # A European option is worth at least max(0, discounted intrinsic).
        # Deep out of the money with a tiny volatility the normal CDF terms
        # fall below the float range, where the two-term difference used to
        # round to a negative price in an ok result.
        reported = {
            "option_type": "put",
            "spot": 95653.0577,
            "strike": 92323.2077,
            "rate": 0.1021,
            "volatility": 0.01,
            "time_years": 0.008388,
            "dividend_yield": 0.1505,
        }
        self.assertGreaterEqual(
            ok("calculate_option_greeks", reported)["data"]["price"], 0.0
        )
        rng = random.Random(867)
        checked = 0
        for _ in range(20000):
            option_type = rng.choice(("call", "put"))
            vol, t = 0.01, rng.uniform(0.001, 0.01)
            r, q = rng.uniform(-0.05, 0.25), rng.uniform(0.0, 0.2)
            spot = math.exp(rng.uniform(math.log(1e-6), math.log(1e6)))
            root = vol * math.sqrt(t)
            depth = rng.uniform(36.5, 39.0)
            drift = (r - q + vol * vol / 2) * t
            # Place d1 (call) or d2 (put) at the chosen depth out of the money.
            log_sk = (
                -depth * root - drift
                if option_type == "call"
                else depth * root + root * root - drift
            )
            strike = spot * math.exp(-log_sk)
            if not 0 < strike <= SPOT_MAX:
                continue
            args = {
                "option_type": option_type,
                "spot": spot,
                "strike": strike,
                "rate": r,
                "volatility": vol,
                "time_years": t,
                "dividend_yield": q,
            }
            price = bs(**args)["price"]
            forward = spot * math.exp(-q * t) - strike * math.exp(-r * t)
            intrinsic = forward if option_type == "call" else -forward
            self.assertGreaterEqual(price, 0.0, args)
            self.assertGreaterEqual(price, intrinsic - 1e-12 * max(spot, strike), args)
            checked += 1
        self.assertGreater(checked, 10000)

    def test_every_admitted_corner_is_finite_or_the_standard_failure(self):
        # The math never raises at an admitted corner; a non-representable
        # value (only gamma at the tiny-spot corners) becomes the standard
        # failure at the tool boundary, never inf or nan in a success body.
        values = (TINY, 1e-303, 1.0, SPOT_MAX)
        for spot, strike in itertools.product(values, values):
            for option_type in ("call", "put"):
                for corner in PARAMETER_CORNERS:
                    args = {
                        "option_type": option_type,
                        "spot": spot,
                        "strike": strike,
                        **corner,
                    }
                    with self.subTest(**args):
                        raw = bs(**args)
                        result = call("calculate_option_greeks", args)
                        if result.is_error:
                            assert_standard_failure(
                                self, "calculate_option_greeks", args
                            )
                            self.assertFalse(
                                all(math.isfinite(v) for v in raw.values()), raw
                            )
                        else:
                            finite_floats(self, result.structured_content["data"])


class DrawdownSimulationTests(unittest.TestCase):
    ARGS: ClassVar[dict] = {
        "annual_drift": 0.07,
        "annual_volatility": 0.16,
        "horizon_days": 252,
        "paths": 300,
        "seed": 11,
    }

    def test_same_seed_same_output_different_seed_different_output(self):
        first = ok("simulate_drawdowns", self.ARGS)
        second = ok("simulate_drawdowns", self.ARGS)
        other = ok("simulate_drawdowns", {**self.ARGS, "seed": 12})
        self.assertEqual(first["data"], second["data"])
        self.assertNotEqual(
            first["data"]["max_drawdown"], other["data"]["max_drawdown"]
        )

    def test_labeled_simulation_and_distribution_is_ordered(self):
        result = ok("simulate_drawdowns", self.ARGS)
        data = result["data"]
        self.assertEqual(result["units"], "simulated")
        self.assertEqual(data["mode"], "simulated")
        self.assertEqual(data["label"], "simulation, not a forecast")
        self.assertIn("Simulation, not a forecast", " ".join(result["limitations"]))
        q = data["max_drawdown"]
        ordered = [q["p05"], q["p25"], q["p50"], q["p75"], q["p95"], q["worst"]]
        self.assertEqual(ordered, sorted(ordered))
        self.assertTrue(0 <= q["p05"] and q["worst"] < 1)
        p = data["probability_max_drawdown"]
        probs = [
            p["at_least_10pct"],
            p["at_least_20pct"],
            p["at_least_30pct"],
            p["at_least_50pct"],
        ]
        self.assertEqual(probs, sorted(probs, reverse=True))

    def test_gbm_terminal_median_matches_closed_form(self):
        # Median of a GBM terminal value is exp((mu - sigma^2/2) T); independent of recall.
        args = {
            "annual_drift": 0.08,
            "annual_volatility": 0.2,
            "horizon_days": 252,
            "paths": 1000,
            "seed": 3,
        }
        data = ok("simulate_drawdowns", args)["data"]
        expected = math.expm1(0.08 - 0.02)
        # Sampling sd of the median at 1,000 paths is about 0.008.
        self.assertAlmostEqual(data["terminal_return"]["p50"], expected, delta=0.03)

    def test_single_step_drawdown_matches_hand_calculation(self):
        drawdowns, _terminal = education.simulate(0.0, 0.2, 1, 10, 5)
        import random

        rng = random.Random(5)
        step_mean = -0.5 * 0.04 / 252
        step_scale = 0.2 * math.sqrt(1 / 252)
        expected = []
        for _ in range(10):
            level = step_mean + step_scale * rng.gauss(0.0, 1.0)
            expected.append(0.0 - math.expm1(min(level, 0.0)))
        self.assertEqual(len(drawdowns), 10)
        for got, want in zip(drawdowns, sorted(expected), strict=True):
            self.assertAlmostEqual(got, want, places=12)
        self.assertTrue(all(math.copysign(1.0, d) > 0 for d in drawdowns))

    def test_maximum_compute_cap_is_fast(self):
        args = {
            "annual_drift": 0.05,
            "annual_volatility": 1.5,
            "horizon_days": 252,
            "paths": 1000,
            "seed": 1,
        }
        self.assertEqual(
            (education.MAX_PATHS, education.MAX_HORIZON_DAYS, education.MAX_PATH_STEPS),
            (1000, 252, 252_000),
        )
        self.assertEqual(args["paths"] * args["horizon_days"], education.MAX_PATH_STEPS)
        start = time.perf_counter()
        ok("simulate_drawdowns", args)
        elapsed = time.perf_counter() - start
        # The cap is the only compute bound: the asyncio deadline cannot
        # interrupt this synchronous loop. Measured about 0.06 s locally.
        self.assertLess(elapsed, 3.0)

    def test_admitted_corners_stay_finite(self):
        # Characterization: this also passes before the corner fix. The
        # simulation sums at most 252 bounded Gaussian steps per path, so
        # expm1 of the level cannot overflow; this pins that at the corners.
        for drift, vol, horizon, seed in itertools.product(
            (-0.5, 0.5), (0.01, 1.5), (1, 252), (0, 2**32 - 1)
        ):
            args = {
                "annual_drift": drift,
                "annual_volatility": vol,
                "horizon_days": horizon,
                "paths": min(education.MAX_PATHS, education.MAX_PATH_STEPS // horizon),
                "seed": seed,
            }
            with self.subTest(**args):
                data = ok("simulate_drawdowns", args)["data"]
                for group in data.values():
                    if isinstance(group, dict):
                        finite_floats(self, group)


class ImpliedVolatilityTests(unittest.TestCase):
    HULL_CALL: ClassVar[dict] = {
        "option_type": "call",
        "market_price": 4.76,
        "spot": 42.0,
        "strike": 40.0,
        "rate": 0.1,
        "time_years": 0.5,
        "vol_low": 0.01,
        "vol_high": 3.0,
    }

    def test_hull_chapter_15_call_inversion(self):
        envelope = ok("calculate_implied_volatility", self.HULL_CALL)
        data = envelope["data"]
        self.assertEqual(envelope["units"], "modeled")
        self.assertEqual(data["equation_id"], "implied-vol-rootfind")
        self.assertEqual(data["model"], "black-scholes-merton")
        self.assertEqual(data["mode"], "modeled")
        self.assertTrue(data["converged"])
        self.assertLessEqual(data["iterations"], education.IV_MAX_ITERATIONS)
        self.assertAlmostEqual(data["implied_volatility"], 0.20, delta=0.001)
        self.assertAlmostEqual(data["model_price"], 4.76, delta=1e-8)
        self.assertAlmostEqual(data["pricing_error"], 0.0, delta=1e-8)
        citations = [s["citation"] for s in envelope["sources"]]
        self.assertIn(education.REGISTRY_SOURCE, citations)
        self.assertIn(education.HULL, citations)

    def test_roundtrip_call_and_put_with_dividends_and_vega(self):
        cases = [
            ("call", 42.0, 40.0, 0.10, 0.20, 0.5, 0.0),
            ("put", 42.0, 40.0, 0.10, 0.20, 0.5, 0.0),
            ("call", 100.0, 110.0, 0.03, 0.45, 2.0, 0.025),
            ("put", 100.0, 90.0, -0.02, 0.65, 1.5, 0.05),
            ("call", 50.0, 50.0, 0.05, 1.80, 0.25, 0.0),
            ("put", 250.0, 260.0, 0.04, 0.08, 5.0, 0.01),
        ]
        for option_type, spot, strike, rate, sigma, time_years, q in cases:
            with self.subTest(
                option_type=option_type,
                spot=spot,
                strike=strike,
                sigma=sigma,
                q=q,
            ):
                forward = education.black_scholes(
                    option_type, spot, strike, rate, sigma, time_years, q
                )
                data = ok(
                    "calculate_implied_volatility",
                    {
                        "option_type": option_type,
                        "market_price": forward["price"],
                        "spot": spot,
                        "strike": strike,
                        "rate": rate,
                        "time_years": time_years,
                        "dividend_yield": q,
                    },
                )["data"]
                self.assertTrue(data["converged"])
                self.assertAlmostEqual(data["implied_volatility"], sigma, delta=1e-7)
                self.assertAlmostEqual(data["pricing_error"], 0.0, delta=1e-8)
                self.assertAlmostEqual(
                    data["vega_per_vol_point"], forward["vega"] / 100.0, delta=1e-5
                )

    def test_exact_bracket_endpoints_converge_immediately(self):
        base = {
            "option_type": "call",
            "spot": 100.0,
            "strike": 100.0,
            "rate": 0.05,
            "time_years": 1.0,
            "vol_low": 0.10,
            "vol_high": 0.50,
        }
        low_price = bs(
            option_type="call",
            spot=100.0,
            strike=100.0,
            rate=0.05,
            volatility=0.10,
            time_years=1.0,
        )["price"]
        high_price = bs(
            option_type="call",
            spot=100.0,
            strike=100.0,
            rate=0.05,
            volatility=0.50,
            time_years=1.0,
        )["price"]
        low_res = ok(
            "calculate_implied_volatility", {**base, "market_price": low_price}
        )["data"]
        high_res = ok(
            "calculate_implied_volatility", {**base, "market_price": high_price}
        )["data"]
        self.assertEqual(low_res["implied_volatility"], 0.10)
        self.assertEqual(low_res["iterations"], 0)
        self.assertEqual(high_res["implied_volatility"], 0.50)
        self.assertEqual(high_res["iterations"], 0)

    def test_no_arbitrage_and_out_of_bracket_prices_fail_closed(self):
        # Call with S=42, K=40, r=0.1, T=0.5: intrinsic ~= 3.9508, upper = 42.0
        intrinsic = 42.0 - 40.0 * math.exp(-0.1 * 0.5)
        bad_prices = [
            intrinsic * 0.5,  # below intrinsic
            intrinsic,  # exactly intrinsic (zero time value)
            42.0,  # at upper bound S*exp(-qT)
            45.0,  # above upper bound
        ]
        for price in bad_prices:
            with self.subTest(market_price=price):
                assert_standard_failure(
                    self,
                    "calculate_implied_volatility",
                    {**self.HULL_CALL, "market_price": price},
                )
        # Price valid for vol=0.20, but outside narrow bracket [0.30, 0.50]
        assert_standard_failure(
            self,
            "calculate_implied_volatility",
            {**self.HULL_CALL, "vol_low": 0.30, "vol_high": 0.50},
        )
        # Put above discounted strike upper bound
        assert_standard_failure(
            self,
            "calculate_implied_volatility",
            {
                "option_type": "put",
                "market_price": 40.0,
                "spot": 42.0,
                "strike": 40.0,
                "rate": 0.1,
                "time_years": 0.5,
            },
        )
        # Flat zero-vega deep ITM bracket where BS(vol_low) == BS(vol_high)
        assert_standard_failure(
            self,
            "calculate_implied_volatility",
            {
                "option_type": "call",
                "market_price": 99.0,
                "spot": 100.0,
                "strike": 1.0,
                "rate": 0.0,
                "time_years": 0.001,
                "vol_low": 1e-4,
                "vol_high": 0.01,
            },
        )


class BootstrapCITests(unittest.TestCase):
    ARGS: ClassVar[dict] = {
        "values": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0],
        "statistic": "mean",
        "confidence_level": 0.95,
        "resamples": 1000,
        "seed": 7,
    }

    def test_deterministic_seeding_and_envelope(self):
        first = ok("calculate_bootstrap_ci", self.ARGS)
        second = ok("calculate_bootstrap_ci", self.ARGS)
        other = ok("calculate_bootstrap_ci", {**self.ARGS, "seed": 8})
        self.assertEqual(first["data"], second["data"])
        self.assertNotEqual(
            (first["data"]["bootstrap_mean"], first["data"]["bootstrap_se"]),
            (other["data"]["bootstrap_mean"], other["data"]["bootstrap_se"]),
        )
        data = first["data"]
        self.assertEqual(first["units"], "modeled")
        self.assertEqual(data["equation_id"], "bootstrap-ci")
        self.assertEqual(data["mode"], "modeled")
        self.assertEqual(
            data["label"], "resampled estimate, not a population guarantee"
        )
        self.assertEqual(data["sample_size"], 10)
        self.assertEqual(data["point_estimate"], 5.5)
        self.assertLessEqual(data["ci_low"], data["point_estimate"])
        self.assertLessEqual(data["point_estimate"], data["ci_high"])
        self.assertGreater(data["bootstrap_se"], 0.0)
        citations = [s["citation"] for s in first["sources"]]
        self.assertIn(education.REGISTRY_SOURCE, citations)
        self.assertIn(education.EFRON_TIBSHIRANI, citations)

    def test_constant_sample_and_median_statistic(self):
        const = ok(
            "calculate_bootstrap_ci",
            {"values": [5.0, 5.0, 5.0, 5.0], "resamples": 200, "seed": 0},
        )["data"]
        self.assertEqual(const["point_estimate"], 5.0)
        self.assertEqual(const["ci_low"], 5.0)
        self.assertEqual(const["ci_high"], 5.0)
        self.assertEqual(const["bootstrap_mean"], 5.0)
        self.assertEqual(const["bootstrap_se"], 0.0)

        med = ok(
            "calculate_bootstrap_ci",
            {
                "values": [1.0, 2.0, 3.0, 100.0, 1000.0],
                "statistic": "median",
                "confidence_level": 0.90,
                "resamples": 500,
                "seed": 42,
            },
        )["data"]
        self.assertEqual(med["point_estimate"], 3.0)
        self.assertLessEqual(med["ci_low"], med["ci_high"])
        self.assertGreaterEqual(med["bootstrap_se"], 0.0)

        even_med = ok(
            "calculate_bootstrap_ci",
            {
                "values": [1.0, 2.0, 4.0, 10.0],
                "statistic": "median",
                "resamples": 200,
                "seed": 5,
            },
        )["data"]
        self.assertEqual(even_med["point_estimate"], 3.0)

    def test_matches_direct_stdlib_resampling_and_confidence_monotonicity(self):
        values = [2.0, 4.0, 6.0, 8.0]
        got = ok(
            "calculate_bootstrap_ci",
            {
                "values": values,
                "statistic": "mean",
                "confidence_level": 0.95,
                "resamples": 100,
                "seed": 19,
            },
        )["data"]
        rng = random.Random(19)
        means = sorted(sum(rng.choices(values, k=4)) / 4 for _ in range(100))
        self.assertEqual(got["ci_low"], round(education.quantile(means, 0.025), 6))
        self.assertEqual(got["ci_high"], round(education.quantile(means, 0.975), 6))

        narrow = ok("calculate_bootstrap_ci", {**self.ARGS, "confidence_level": 0.50})[
            "data"
        ]
        wide = ok("calculate_bootstrap_ci", {**self.ARGS, "confidence_level": 0.99})[
            "data"
        ]
        self.assertLessEqual(wide["ci_low"], narrow["ci_low"])
        self.assertGreaterEqual(wide["ci_high"], narrow["ci_high"])

    def test_max_compute_cap_is_fast_and_extreme_values_stay_finite(self):
        big_values = [float(i) for i in range(500)]
        start = time.perf_counter()
        data = ok(
            "calculate_bootstrap_ci",
            {
                "values": big_values,
                "statistic": "median",
                "resamples": 1000,
                "seed": 3,
            },
        )["data"]
        elapsed = time.perf_counter() - start
        self.assertLess(elapsed, 1.0)
        finite_floats(self, data)

        extreme = ok(
            "calculate_bootstrap_ci",
            {
                "values": [-1e12, 1e12, -1e12, 1e12],
                "statistic": "mean",
                "resamples": 100,
                "seed": 1,
            },
        )["data"]
        finite_floats(self, extreme)


class ShannonEntropyTests(unittest.TestCase):
    def test_worked_example_and_unnormalized_weights(self):
        envelope = ok(
            "calculate_shannon_entropy",
            {"weights": [0.5, 0.25, 0.25], "unit": "bits"},
        )
        data = envelope["data"]
        self.assertEqual(envelope["units"], "modeled")
        self.assertEqual(data["equation_id"], "shannon-entropy")
        self.assertEqual(data["input_mode"], "weights")
        self.assertEqual(data["unit"], "bits")
        self.assertEqual(data["mode"], "modeled")
        self.assertEqual(data["bucket_count"], 3)
        self.assertEqual(data["nonzero_bucket_count"], 3)
        self.assertAlmostEqual(data["total_weight"], 1.0)
        self.assertAlmostEqual(data["entropy"], 1.5, places=12)
        self.assertAlmostEqual(data["max_entropy"], math.log2(3), places=12)
        self.assertAlmostEqual(data["normalized_entropy"], 0.946395, places=6)
        self.assertIsNone(data["normalized_entropy_reason"])
        self.assertAlmostEqual(data["perplexity"], 2.0**1.5, places=12)
        self.assertAlmostEqual(data["kl_from_uniform"], math.log2(3) - 1.5, places=12)
        self.assertIsNone(data["outcome_probability"])
        self.assertIsNone(data["outcome_surprisal"])
        self.assertIsNone(data["reference_cross_entropy"])
        self.assertIsNone(data["reference_kl_divergence"])
        self.assertIsNone(data["reference_outcome_surprisal"])
        citations = [s["citation"] for s in envelope["sources"]]
        self.assertIn(education.REGISTRY_SOURCE, citations)
        self.assertIn(education.ENTROPY_EXPLORER_URL, citations)
        self.assertIn(education.COVER_THOMAS, citations)

        scaled = ok(
            "calculate_shannon_entropy",
            {"weights": [20.0, 10.0, 10.0], "unit": "bits"},
        )["data"]
        self.assertEqual(scaled["total_weight"], 40.0)
        self.assertAlmostEqual(scaled["entropy"], data["entropy"], places=12)
        self.assertAlmostEqual(
            scaled["normalized_entropy"], data["normalized_entropy"], places=12
        )

    def test_single_bucket_zero_weights_and_nats_conversion(self):
        single = ok("calculate_shannon_entropy", {"weights": [7.5]})["data"]
        self.assertEqual(single["bucket_count"], 1)
        self.assertEqual(single["nonzero_bucket_count"], 1)
        self.assertEqual(single["entropy"], 0.0)
        self.assertEqual(single["max_entropy"], 0.0)
        self.assertIsNone(single["normalized_entropy"])
        self.assertTrue(single["normalized_entropy_reason"])
        self.assertEqual(single["perplexity"], 1.0)
        self.assertEqual(single["kl_from_uniform"], 0.0)

        sparse = ok("calculate_shannon_entropy", {"weights": [0.5, 0.5, 0.0, 0.0]})[
            "data"
        ]
        self.assertEqual(sparse["bucket_count"], 4)
        self.assertEqual(sparse["nonzero_bucket_count"], 2)
        self.assertAlmostEqual(sparse["entropy"], 1.0, places=12)
        self.assertAlmostEqual(sparse["max_entropy"], 2.0, places=12)
        self.assertAlmostEqual(sparse["normalized_entropy"], 0.5, places=12)
        self.assertAlmostEqual(sparse["kl_from_uniform"], 1.0, places=12)

        bits = ok(
            "calculate_shannon_entropy",
            {"weights": [0.5, 0.25, 0.25], "unit": "bits"},
        )["data"]
        nats = ok(
            "calculate_shannon_entropy",
            {"weights": [0.5, 0.25, 0.25], "unit": "nats"},
        )["data"]
        self.assertAlmostEqual(
            nats["entropy"], bits["entropy"] * math.log(2.0), places=12
        )
        self.assertAlmostEqual(nats["perplexity"], bits["perplexity"], places=12)

    def test_outcome_surprisal_and_reference_divergences(self):
        same = ok(
            "calculate_shannon_entropy",
            {
                "weights": [0.5, 0.25, 0.25],
                "reference_weights": [2.0, 1.0, 1.0],
                "outcome_index": 1,
                "unit": "bits",
            },
        )["data"]
        self.assertAlmostEqual(same["outcome_probability"], 0.25, places=12)
        self.assertAlmostEqual(same["outcome_surprisal"], 2.0, places=12)
        self.assertAlmostEqual(same["reference_cross_entropy"], 1.5, places=12)
        self.assertAlmostEqual(same["reference_kl_divergence"], 0.0, places=12)
        self.assertAlmostEqual(same["reference_outcome_surprisal"], 2.0, places=12)

        diff = ok(
            "calculate_shannon_entropy",
            {
                "weights": [0.5, 0.5],
                "reference_weights": [0.25, 0.75],
                "outcome_index": 0,
                "unit": "bits",
            },
        )["data"]
        want_ce = -(0.5 * math.log2(0.25) + 0.5 * math.log2(0.75))
        self.assertAlmostEqual(diff["reference_cross_entropy"], want_ce, places=12)
        self.assertAlmostEqual(
            diff["reference_kl_divergence"], want_ce - 1.0, places=12
        )
        self.assertAlmostEqual(diff["reference_outcome_surprisal"], 2.0, places=12)

        # Zero weight in P is allowed to have zero weight in Q.
        zero_support = ok(
            "calculate_shannon_entropy",
            {"weights": [1.0, 0.0], "reference_weights": [1.0, 0.0]},
        )["data"]
        self.assertEqual(zero_support["reference_kl_divergence"], 0.0)
        self.assertIsNone(zero_support["outcome_probability"])
        self.assertIsNone(zero_support["outcome_surprisal"])
        self.assertIsNone(zero_support["reference_outcome_surprisal"])

        outcome_only = ok(
            "calculate_shannon_entropy",
            {"weights": [0.5, 0.25, 0.25], "outcome_index": 0},
        )["data"]
        self.assertAlmostEqual(outcome_only["outcome_probability"], 0.5, places=12)
        self.assertAlmostEqual(outcome_only["outcome_surprisal"], 1.0, places=12)
        self.assertIsNone(outcome_only["reference_cross_entropy"])
        self.assertIsNone(outcome_only["reference_kl_divergence"])
        self.assertIsNone(outcome_only["reference_outcome_surprisal"])

    def test_text_modes_and_strict_non_reflection(self):
        char_data = ok("calculate_shannon_entropy", {"text": "aabb"})["data"]
        self.assertEqual(char_data["input_mode"], "text_char")
        self.assertEqual(char_data["bucket_count"], 2)
        self.assertEqual(char_data["total_weight"], 4.0)
        self.assertAlmostEqual(char_data["entropy"], 1.0, places=12)
        self.assertAlmostEqual(char_data["normalized_entropy"], 1.0, places=12)

        single_char = ok("calculate_shannon_entropy", {"text": "zzzz"})["data"]
        self.assertEqual(single_char["input_mode"], "text_char")
        self.assertEqual(single_char["bucket_count"], 1)
        self.assertEqual(single_char["total_weight"], 4.0)
        self.assertEqual(single_char["entropy"], 0.0)
        self.assertIsNone(single_char["normalized_entropy"])
        self.assertTrue(single_char["normalized_entropy_reason"])

        word_data = ok(
            "calculate_shannon_entropy",
            {"text": "alpha beta alpha beta", "tokenization": "word"},
        )["data"]
        self.assertEqual(word_data["input_mode"], "text_word")
        self.assertEqual(word_data["bucket_count"], 2)
        self.assertEqual(word_data["total_weight"], 4.0)
        self.assertAlmostEqual(word_data["entropy"], 1.0, places=12)

        # Raw text must never appear in success bodies, failure bodies, or logs.
        sentinel = "PRIVATE_TEXT_SENTINEL_987654"
        stream = io.StringIO()
        sink = logging.StreamHandler(stream)
        logging.getLogger().addHandler(sink)
        try:
            good = call("calculate_shannon_entropy", {"text": sentinel})
            self.assertFalse(good.is_error)
            self.assertNotIn(sentinel, json.dumps(good.structured_content))
            self.assertNotIn(sentinel, good.content[0].text)

            too_many_chars = sentinel + "".join(chr(0x4E00 + i) for i in range(1001))
            bad_char = call("calculate_shannon_entropy", {"text": too_many_chars})
            self.assertTrue(bad_char.is_error)
            self.assertNotIn(sentinel, json.dumps(bad_char.structured_content))
            self.assertNotIn(sentinel, bad_char.content[0].text)

            too_many_words = " ".join([sentinel] + [f"tok{i}" for i in range(1000)])
            bad_word = call(
                "calculate_shannon_entropy",
                {"text": too_many_words, "tokenization": "word"},
            )
            self.assertTrue(bad_word.is_error)
            self.assertNotIn(sentinel, json.dumps(bad_word.structured_content))

            bad_extra = call(
                "calculate_shannon_entropy",
                {"text": sentinel, "outcome_index": 0},
            )
            self.assertTrue(bad_extra.is_error)
            self.assertNotIn(sentinel, json.dumps(bad_extra.structured_content))
        finally:
            logging.getLogger().removeHandler(sink)
        self.assertNotIn(sentinel, stream.getvalue())


class RejectionTests(unittest.TestCase):
    def test_out_of_range_nonfinite_and_mistyped_inputs_fail_closed(self):
        greek = {"option_type": "call", **HULL_15}
        sim = DrawdownSimulationTests.ARGS
        iv = ImpliedVolatilityTests.HULL_CALL
        boot = BootstrapCITests.ARGS
        cases = [
            ("calculate_option_greeks", {**greek, "spot": 0}),
            ("calculate_option_greeks", {**greek, "spot": 1_000_001}),
            ("calculate_option_greeks", {**greek, "strike": -1}),
            ("calculate_option_greeks", {**greek, "rate": 0.26}),
            ("calculate_option_greeks", {**greek, "volatility": 0.0}),
            ("calculate_option_greeks", {**greek, "volatility": 3.1}),
            ("calculate_option_greeks", {**greek, "time_years": 0}),
            ("calculate_option_greeks", {**greek, "time_years": 31}),
            ("calculate_option_greeks", {**greek, "dividend_yield": 0.5}),
            ("calculate_option_greeks", {**greek, "spot": float("nan")}),
            ("calculate_option_greeks", {**greek, "volatility": float("inf")}),
            ("calculate_option_greeks", {**greek, "spot": True}),
            ("calculate_option_greeks", {**greek, "spot": "42"}),
            ("calculate_option_greeks", {**greek, "option_type": "american"}),
            ("calculate_option_greeks", {**greek, "model": "heston"}),
            (
                "calculate_option_greeks",
                {k: v for k, v in greek.items() if k != "strike"},
            ),
            ("calculate_implied_volatility", {**iv, "market_price": 0}),
            ("calculate_implied_volatility", {**iv, "market_price": 1_000_001}),
            ("calculate_implied_volatility", {**iv, "market_price": float("nan")}),
            ("calculate_implied_volatility", {**iv, "vol_low": 1e-6}),
            ("calculate_implied_volatility", {**iv, "vol_high": 5.1}),
            ("calculate_implied_volatility", {**iv, "vol_low": 0.5, "vol_high": 0.5}),
            ("calculate_implied_volatility", {**iv, "vol_low": 1.0, "vol_high": 0.5}),
            ("calculate_implied_volatility", {**iv, "spot": True}),
            ("calculate_implied_volatility", {**iv, "extra": 1}),
            ("simulate_drawdowns", {**sim, "paths": 9}),
            ("simulate_drawdowns", {**sim, "paths": 1001}),
            ("simulate_drawdowns", {**sim, "horizon_days": 0}),
            ("simulate_drawdowns", {**sim, "horizon_days": 253}),
            ("simulate_drawdowns", {**sim, "paths": 1001, "horizon_days": 252}),
            ("simulate_drawdowns", {**sim, "annual_drift": 0.6}),
            ("simulate_drawdowns", {**sim, "annual_volatility": 0.0}),
            ("simulate_drawdowns", {**sim, "annual_volatility": 1.6}),
            ("simulate_drawdowns", {**sim, "seed": -1}),
            ("simulate_drawdowns", {**sim, "seed": 2**32}),
            ("simulate_drawdowns", {**sim, "seed": 1.5}),
            ("simulate_drawdowns", {**sim, "annual_drift": float("nan")}),
            ("simulate_drawdowns", {**sim, "returns": [0.01, -0.02]}),
            ("calculate_bootstrap_ci", {**boot, "values": [1.0]}),
            ("calculate_bootstrap_ci", {**boot, "values": [1.0] * 501}),
            ("calculate_bootstrap_ci", {**boot, "values": [1.0, float("inf")]}),
            ("calculate_bootstrap_ci", {**boot, "values": [1.0, 2e12]}),
            ("calculate_bootstrap_ci", {**boot, "values": [True, 2.0]}),
            ("calculate_bootstrap_ci", {**boot, "statistic": "std"}),
            ("calculate_bootstrap_ci", {**boot, "confidence_level": 0.49}),
            ("calculate_bootstrap_ci", {**boot, "confidence_level": 0.9999}),
            ("calculate_bootstrap_ci", {**boot, "resamples": 99}),
            ("calculate_bootstrap_ci", {**boot, "resamples": 2001}),
            (
                "calculate_bootstrap_ci",
                {**boot, "values": [1.0] * 500, "resamples": 1001},
            ),
            ("calculate_bootstrap_ci", {**boot, "seed": -1}),
            ("calculate_bootstrap_ci", {**boot, "seed": 2**32}),
            ("calculate_bootstrap_ci", {**boot, "extra": 1}),
            ("calculate_shannon_entropy", {}),
            (
                "calculate_shannon_entropy",
                {"weights": [0.5, 0.5], "text": "ab"},
            ),
            ("calculate_shannon_entropy", {"weights": []}),
            ("calculate_shannon_entropy", {"weights": [0.0, 0.0]}),
            ("calculate_shannon_entropy", {"weights": [-0.1, 1.0]}),
            ("calculate_shannon_entropy", {"weights": [1e13, 1.0]}),
            ("calculate_shannon_entropy", {"weights": [1.0] * 1001}),
            ("calculate_shannon_entropy", {"weights": [float("nan"), 1.0]}),
            (
                "calculate_shannon_entropy",
                {"weights": [0.5, 0.5], "tokenization": "char"},
            ),
            (
                "calculate_shannon_entropy",
                {"weights": [0.5, 0.5], "reference_weights": [1.0]},
            ),
            (
                "calculate_shannon_entropy",
                {"weights": [0.5, 0.5], "reference_weights": [0.0, 0.0]},
            ),
            (
                "calculate_shannon_entropy",
                {"weights": [0.5, 0.5], "reference_weights": [1.0, 0.0]},
            ),
            (
                "calculate_shannon_entropy",
                {"weights": [0.5, 0.5], "outcome_index": 2},
            ),
            (
                "calculate_shannon_entropy",
                {"weights": [1.0, 0.0], "outcome_index": 1},
            ),
            ("calculate_shannon_entropy", {"text": ""}),
            ("calculate_shannon_entropy", {"text": "a" * 4097}),
            (
                "calculate_shannon_entropy",
                {"text": "   \t\n  ", "tokenization": "word"},
            ),
            (
                "calculate_shannon_entropy",
                {"text": "ab", "reference_weights": [0.5, 0.5]},
            ),
            (
                "calculate_shannon_entropy",
                {"text": "ab", "outcome_index": 0},
            ),
            (
                "calculate_shannon_entropy",
                {"weights": [0.5, 0.5], "unit": "bans"},
            ),
            (
                "calculate_shannon_entropy",
                {"weights": [0.5, 0.5], "extra": True},
            ),
            ("list_equations", {"topic": "finance-engine"}),
            ("list_equations", {"limit": 51}),
            ("list_equations", {"cursor": "malformed"}),
            ("list_equations", {"tags": ["finance-engine"]}),
            ("get_equation", {"equation_id": "../registry"}),
            ("get_equation", {"equation_id": "black-scholes", "include": "usedIn"}),
        ]
        for name, arguments in cases:
            with self.subTest(name=name, arguments=arguments):
                assert_standard_failure(self, name, arguments)

    def test_proprietary_and_unknown_equation_ids_are_rejected(self):
        # These exist in the broader site registry but are engine, coach or
        # other private entries, not part of the public textbook allowlist.
        for equation_id in (
            "kelly-fraction",
            "stationary-bootstrap",
            "grade-hysteresis",
            "isotonic-regression",
            "brier-murphy",
            "icir-shrinkage",
            "deflated-sharpe",
            "digest-entropy-diversity",
            "banister-model",
            "not-an-equation",
        ):
            with self.subTest(equation_id=equation_id):
                assert_standard_failure(
                    self, "get_equation", {"equation_id": equation_id}
                )
        listed = {row["id"] for row in ok("list_equations", {"limit": 50})["data"]}
        self.assertEqual(listed, set(education.EQUATIONS))
        self.assertFalse(
            listed & {"kelly-fraction", "stationary-bootstrap", "grade-hysteresis"}
        )


class EquationCatalogTests(unittest.TestCase):
    DENIED_KEYS: ClassVar[set] = {"tags", "usedIn", "repoPath", "opportunity", "notes"}

    def test_allowlist_is_exact_and_entries_are_complete(self):
        self.assertEqual(
            list(education.EQUATIONS),
            [
                "black-scholes",
                "implied-vol-rootfind",
                "gbm-monte-carlo",
                "bootstrap-ci",
                "shannon-entropy",
            ],
        )
        self.assertEqual(
            {
                eq_id: entry["related_tool"]
                for eq_id, entry in education.EQUATIONS.items()
            },
            {
                "black-scholes": "calculate_option_greeks",
                "implied-vol-rootfind": "calculate_implied_volatility",
                "gbm-monte-carlo": "simulate_drawdowns",
                "bootstrap-ci": "calculate_bootstrap_ci",
                "shannon-entropy": "calculate_shannon_entropy",
            },
        )
        for equation_id in education.EQUATIONS:
            result = ok("get_equation", {"equation_id": equation_id})
            data = result["data"]
            self.assertEqual(data["id"], equation_id)
            self.assertIn(data["related_tool"], education.TOOLS)
            self.assertTrue(data["latex"] and data["plain"] and data["reference"])
            self.assertTrue(data["variables"] and data["assumptions"])
            self.assertTrue(
                data["worked_example"]["setup"] and data["worked_example"]["result"]
            )
            self.assertTrue(all(v["unit"] for v in data["variables"]))
            self.assertEqual(result["units"], "published_text")
            citations = [s["citation"] for s in result["sources"]]
            self.assertIn(education.REGISTRY_SOURCE, citations)
            if equation_id == "shannon-entropy":
                self.assertIn(education.ENTROPY_EXPLORER_URL, citations)
            self.assertFalse(self.DENIED_KEYS & set(data))
            text = json.dumps(result)
            for marker in ("src/finance", "repoPath", "finance-engine"):
                self.assertNotIn(marker, text)

    def test_topic_filter_and_pagination(self):
        stochastic = ok("list_equations", {"topic": "stochastic-processes"})["data"]
        self.assertEqual(
            [row["id"] for row in stochastic],
            ["black-scholes", "implied-vol-rootfind", "gbm-monte-carlo"],
        )
        first = ok("list_equations", {"limit": 2})
        self.assertTrue(first["pagination"]["truncated"])
        token = first["pagination"]["next_cursor"]
        second = ok("list_equations", {"limit": 2, "cursor": token})
        self.assertEqual(len({r["id"] for r in first["data"] + second["data"]}), 4)
        # A cursor is bound to its filter.
        assert_standard_failure(
            self,
            "list_equations",
            {"limit": 2, "cursor": token, "topic": "information-theory"},
        )

    def test_cursor_is_bound_to_the_tool_version(self):
        args = education.EquationListing.model_validate({"limit": 2})
        first = education.execute("list_equations", args, "1.0.0")
        token = first["pagination"]["next_cursor"]
        follow = education.EquationListing.model_validate({"limit": 2, "cursor": token})
        self.assertEqual(
            education.execute("list_equations", follow, "1.0.0")["pagination"]["count"],
            2,
        )
        with self.assertRaises(education.InvalidEducationRequest):
            education.execute("list_equations", follow, "1.0.1")

    def test_worked_examples_reproduce_with_the_calculator(self):
        hull = ok("calculate_option_greeks", {"option_type": "call", **HULL_15})["data"]
        self.assertIn(
            "C = 4.76", education.EQUATIONS["black-scholes"]["worked_example"]["result"]
        )
        self.assertEqual(round(hull["price"], 2), 4.76)
        gbm = 100 * math.exp(0.06 / 252 + 0.2 * math.sqrt(1 / 252))
        self.assertIn(
            f"{gbm:.2f}",
            education.EQUATIONS["gbm-monte-carlo"]["worked_example"]["result"],
        )
        entropy_data = ok(
            "calculate_shannon_entropy", {"weights": [0.5, 0.25, 0.25], "unit": "bits"}
        )["data"]
        self.assertAlmostEqual(entropy_data["entropy"], 1.5, places=12)
        self.assertIn(
            f"{entropy_data['normalized_entropy']:.3f}",
            education.EQUATIONS["shannon-entropy"]["worked_example"]["result"],
        )
        iv_data = ok("calculate_implied_volatility", ImpliedVolatilityTests.HULL_CALL)[
            "data"
        ]
        self.assertAlmostEqual(iv_data["implied_volatility"], 0.20, delta=0.001)
        boot_data = ok(
            "calculate_bootstrap_ci", education.EXAMPLES["calculate_bootstrap_ci"]
        )["data"]
        self.assertLess(boot_data["ci_low"], boot_data["ci_high"])


class DiscoveryTests(unittest.TestCase):
    def test_live_tool_definitions_are_read_only_with_documented_bounds(self):
        tools = {tool.name: tool for tool in asyncio.run(live_server().list_tools())}
        for name in NEW_TOOLS:
            tool = tools[name]
            self.assertEqual(tool.title, education.TITLES[name])
            self.assertTrue(tool.annotations.read_only_hint)
            self.assertFalse(tool.annotations.destructive_hint)
            self.assertTrue(tool.annotations.idempotent_hint)
            self.assertFalse(tool.annotations.open_world_hint)
            self.assertIn("Example:", tool.description)
            self.assertFalse(tool.input_schema["additionalProperties"])
            for field, spec in tool.input_schema["properties"].items():
                self.assertTrue(spec.get("description"), (name, field))
        greeks = tools["calculate_option_greeks"].input_schema["properties"]
        self.assertEqual(greeks["volatility"]["maximum"], 3.0)
        self.assertEqual(greeks["spot"]["exclusiveMinimum"], 0)
        sim = tools["simulate_drawdowns"]
        self.assertEqual(sim.input_schema["properties"]["paths"]["maximum"], 1000)
        self.assertEqual(sim.input_schema["properties"]["horizon_days"]["maximum"], 252)
        self.assertIn("252,000", sim.description)
        self.assertIn("simulation, not a forecast", sim.description.lower())
        iv = tools["calculate_implied_volatility"].input_schema["properties"]
        self.assertEqual(iv["market_price"]["exclusiveMinimum"], 0)
        self.assertEqual(iv["vol_high"]["maximum"], 5.0)
        boot = tools["calculate_bootstrap_ci"]
        self.assertEqual(boot.input_schema["properties"]["resamples"]["maximum"], 2000)
        self.assertIn("500,000", boot.description)
        self.assertIn(
            "resampled estimate, not a population guarantee", boot.description.lower()
        )
        ent = tools["calculate_shannon_entropy"]
        self.assertIn("never echoed", ent.description.lower())

    def test_education_tools_released_in_live_registry_catalog_build_and_telemetry(
        self,
    ):
        self.assertEqual(set(education.TOOLS), set(NEW_TOOLS))
        self.assertGreaterEqual(len(REGISTRY), 12)
        self.assertFalse(set(NEW_TOOLS) & set(IMPLEMENTED_UNRELEASED))
        self.assertIn("education.py", build.RUNTIME_FILES)
        for name in NEW_TOOLS:
            self.assertIn(name, REGISTRY)
            self.assertIn(name, usage_report.TOOLS)
            self.assertEqual(
                INVENTORY[name],
                {"wave": "next", "release_state": "released", "version": VERSION},
            )
        catalog_names = {t["name"] for t in generated_catalog()["tools"]}
        self.assertTrue(set(NEW_TOOLS) <= catalog_names)
        checked_in = json.loads(
            (Path(__file__).parents[1] / "generated" / "catalog.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(checked_in, generated_catalog())

    def test_each_example_succeeds_through_the_live_server(self):
        server = live_server()
        listed = {tool.name for tool in asyncio.run(server.list_tools())}
        self.assertEqual(listed, set(REGISTRY))
        self.assertTrue(set(NEW_TOOLS) <= listed)
        for name in NEW_TOOLS:
            with self.subTest(name=name):
                result = ok(name, education.EXAMPLES[name])
                self.assertEqual(result["tool_version"], VERSION)

    def test_education_module_imports_only_stdlib_math_and_package_models(self):
        tree = ast.parse(
            (Path(__file__).parents[1] / "education.py").read_text(encoding="utf-8")
        )
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add(("." * node.level) + (node.module or ""))
        self.assertEqual(
            imported,
            {
                "base64",
                "hashlib",
                "json",
                "math",
                "random",
                "datetime",
                "typing",
                "pydantic",
                ".models",
            },
        )


if __name__ == "__main__":
    unittest.main()
