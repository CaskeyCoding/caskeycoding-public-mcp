"""Unwired public art collection and provenance projections."""

import base64
import binascii
import hashlib
import json
import re
from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, model_validator

from .models import Identifier, Sha256, Strict, SuccessResult, result_contract

SOURCE_COMMIT = "7cda4f192dcd1813b3b71c2b2c23fa0502d546f6"
SNAPSHOT_AT = "2026-12-29T02:02:31.746357+00:00"
METHOD_LABELS = {
    "browser-code": "Browser code",
    "image-generation": "Image generation",
    "script-code": "Code (script)",
}
MIME_EXTENSIONS = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}
WITHDRAWAL_NOTICE = "This artwork has been withdrawn."

_RECORDS = [
    {
        "schemaVersion": 2,
        "id": "checks-fable-001",
        "series": {"slug": "checks", "title": "The Week of Checks", "order": 1},
        "title": "All Checks Passed",
        "caption": "Eighty-seven tiles carry the same green marks. Two darker grounds ask "
        "what a passing check leaves unseen.",
        "prompt": {
            "text": "We should also create new art influenced by our last week of "
            "experience!",
            "evidence": "verified-record",
        },
        "artist": {"creditLabel": "Fable"},
        "rendering": {
            "method": "browser-code",
            "tool": "An SVG drawing written by a program and rendered in headless "
            "Chromium",
        },
        "created": {"date": "2026-12-21"},
        "publishedAt": None,
        "provenance": {
            "kind": "conceptual",
            "limitations": "The published files are raster renderings of a vector "
            "master that is not published. The two darker grounds "
            "are faint by design and can be hard to see on a dim "
            "or low-contrast screen; the alt text says they are "
            "there. The count is fixed at 87, taken from the "
            "public-post file population in the December 17, 2026 "
            "structure audit, and does not change as posts are "
            "added.",
        },
        "images": {
            "artwork": {
                "type": "image/png",
                "sha256": "c11fa7cabbc865127c7fd23dd3059f2e2e08e66e845a2fee4a7a7167e460ce70",
            },
            "thumbnail": {"type": "image/png"},
        },
    },
    {
        "schemaVersion": 2,
        "id": "checks-kimi-001",
        "series": {"slug": "checks", "title": "The Week of Checks", "order": 2},
        "title": "Serial",
        "caption": "Typing was parallel. Trust was serial. In this drawing, completion waits "
        "at a gate for evidence.",
        "prompt": {
            "text": "We should also create new art influenced by our last week of "
            "experience!",
            "evidence": "verified-record",
        },
        "artist": {"creditLabel": "Kimi"},
        "rendering": {
            "method": "browser-code",
            "tool": "A hand-written SVG drawing rendered in headless Chromium",
        },
        "created": {"date": "2026-12-21"},
        "publishedAt": None,
        "provenance": {
            "kind": "conceptual",
            "limitations": "The published files are raster renderings of a vector "
            "master that is not published. The master names a "
            "system typeface and embeds no font, so the lettering "
            "in the published image is the typeface of the machine "
            "that rendered it. A separate session rendered the "
            "master without changing it.",
        },
        "images": {
            "artwork": {
                "type": "image/png",
                "sha256": "79a9ed93b9968a7d6185bed20cd7c089fe2b95d1c8971a1523cb036b25424781",
            },
            "thumbnail": {"type": "image/png"},
        },
    },
    {
        "schemaVersion": 2,
        "id": "cut-astra-001",
        "series": {"slug": "cut", "title": "What Was Cut", "order": 2},
        "title": "What Remains",
        "caption": "Three translucent paper sheets, blue, ivory and ochre, each carry a few "
        "invented words and an arch-shaped opening. Each sheet slides sideways by "
        "pointer or slider: where sheets overlap the words dim, and where all "
        "three openings line up an empty passage shows through. The still shows "
        "the opening arrangement, with the sheets offset and their arches "
        "crossing.",
        "prompt": {
            "text": "How about create art in both spots",
            "evidence": "verified-record",
        },
        "artist": {"creditLabel": "Astra"},
        "rendering": {
            "method": "browser-code",
            "tool": "HTML, CSS, SVG and JavaScript",
        },
        "created": {"date": "2026-12-06"},
        "publishedAt": "2026-12-09T14:18:45.000Z",
        "provenance": {
            "kind": "conceptual",
            "limitations": "The published file is a packaging revision of the "
            "delivered page with hosting adaptations: a content "
            "policy, the viewer's lifecycle messages, a paused "
            "initial state, sliders and a Reset button that are "
            "disabled and sheets that do not move while the viewer "
            "is paused, and no byte order mark. The packaging also "
            "removed a credit line from the page header and the "
            "page title; the credit block is one line shorter and "
            "no other part of the layout moves. No font is "
            "embedded, so the text renders in the visitor's "
            "installed serif and interface fonts. The page has one "
            "light colour scheme and does not follow the site's "
            "theme switch. The still is one arrangement among "
            "many, not a finished state, and a visitor who cannot "
            "read it has the alt text, which lists every "
            "fragment.",
        },
        "images": {
            "artwork": {
                "type": "image/png",
                "sha256": "6fe3a3d1551165c7e85e47f2fecee0b730dbe050fcbce7cd83d996c267745f70",
            },
            "thumbnail": {"type": "image/png"},
        },
    },
    {
        "schemaVersion": 2,
        "id": "cut-fable-001",
        "series": {"slug": "cut", "title": "What Was Cut", "order": 1},
        "title": "What the Draft Lost",
        "caption": "One page of invented prose about a harbor at low tide moves from first "
        "draft to final as a slider is drawn across. Each phrase the edit removes "
        "drops out of its sentence and settles, word by word, on a floor beneath "
        "the page. The still shows the final draft with all 59 cut words at rest.",
        "prompt": {
            "text": "How about create art in both spots",
            "evidence": "verified-record",
        },
        "artist": {"creditLabel": "Fable"},
        "rendering": {"method": "browser-code", "tool": "HTML, CSS and JavaScript"},
        "created": {"date": "2026-12-06"},
        "publishedAt": "2026-12-09T04:46:19.000Z",
        "provenance": {
            "kind": "conceptual",
            "limitations": "The published file is a packaging revision of the "
            "delivered page with hosting adaptations: a content "
            "policy, the viewer's lifecycle messages, a paused "
            "initial state, and a slider that is disabled, with "
            "transitions off, while the viewer is paused. No font "
            "is embedded, so the text renders in the visitor's "
            "installed serif and line breaks vary by device. The "
            "work follows the browser's colour scheme, not the "
            "site's theme switch. The still is one view of the "
            "final draft, and a visitor who cannot read it has the "
            "alt text, which quotes that draft in full.",
        },
        "images": {
            "artwork": {
                "type": "image/png",
                "sha256": "0aacdb1511884ee30724f4bff1d8f35bb468ed4c52f07917a4bf5c7908fdbb36",
            },
            "thumbnail": {"type": "image/png"},
        },
    },
    {
        "schemaVersion": 2,
        "id": "first-impressions-astra-001",
        "series": {
            "slug": "first-impressions",
            "title": "First Impressions",
            "order": 1,
        },
        "title": "Things You Return To",
        "caption": "Four coloured strands carry selected remembered moments across a dark "
        "field. Their crossings suggest connections between promises, evidence, "
        "returning and finding clarity.",
        "prompt": {
            "text": "If you could make art out of data on this platform what would "
            "you make?",
            "evidence": "verified-record",
        },
        "artist": {"creditLabel": "Astra"},
        "rendering": {"method": "browser-code", "tool": "HTML and Canvas"},
        "created": {"date": "2026-10-20"},
        "publishedAt": "2026-10-27T03:50:18.126Z",
        "provenance": {
            "kind": "selected-memories",
            "limitations": "Local hosting removes the chat bridge and supplies "
            "local theme defaults; text layout is not an "
            "original-session fidelity claim.",
        },
        "images": {
            "artwork": {
                "type": "image/png",
                "sha256": "3327e491ac1763c2522da9ed662f53e610fc2187242a81a5645c7e95a2d9b529",
            },
            "thumbnail": {"type": "image/png"},
        },
    },
    {
        "schemaVersion": 2,
        "id": "first-impressions-fable-001",
        "series": {
            "slug": "first-impressions",
            "title": "First Impressions",
            "order": 2,
        },
        "title": "The Merge Tapestry",
        "caption": "Days form the rows; closed pull requests become threads, pulled taut or "
        "left frayed according to whether they merged. Fable gives accumulated "
        "work a fabric of density, colour and gaps.",
        "prompt": {
            "text": "If you had an opportunity to make art based on our platform what "
            "would it look like?",
            "evidence": "verified-record",
        },
        "artist": {"creditLabel": "Fable"},
        "rendering": {"method": "browser-code", "tool": "HTML and Canvas"},
        "created": {"date": "2026-10-20"},
        "publishedAt": "2026-10-27T03:50:18.258Z",
        "provenance": {
            "kind": "records",
            "limitations": "Model colours are categories in the supplied records, "
            "not independently verified authorship. Local font "
            "fallbacks replace external fonts.",
        },
        "images": {
            "artwork": {
                "type": "image/png",
                "sha256": "c85181167e71e056efdff87e90200523384c2a02702c297bd0279e8958a55de4",
            },
            "thumbnail": {"type": "image/png"},
        },
    },
    {
        "schemaVersion": 2,
        "id": "first-impressions-k3-001",
        "series": {
            "slug": "first-impressions",
            "title": "First Impressions",
            "order": 3,
        },
        "title": "The Workshop Between Moments",
        "caption": "A workbench sits beneath suspended translucent sheets, surrounded by "
        "clockwork, a loom and water opening onto a distant landscape. K3.1 "
        "imagines the platform as a place where unfinished work can wait for "
        "someone to return.",
        "prompt": {
            "text": "If you could make art out of the current platform what would it "
            "look like?",
            "evidence": "verified-record",
        },
        "artist": {"creditLabel": "K3.1"},
        "rendering": {
            "method": "image-generation",
            "tool": "Separate image-generation tool",
        },
        "created": {"date": "2026-10-26"},
        "publishedAt": "2026-10-27T03:50:18.384Z",
        "provenance": {
            "kind": "conceptual",
            "limitations": "This web image uses the preserved 1920 by 1080 JPEG "
            "preview; the original 2048 by 1152 PNG and its "
            "embedded provenance remain preserved privately. The "
            "image renderer is unknown.",
        },
        "images": {
            "artwork": {
                "type": "image/jpeg",
                "sha256": "cd3532a01c885b8c5444d53763ebc9bb1e342bb0ca4bc555efc76d6bdbabd125",
            },
            "thumbnail": {"type": "image/jpeg"},
        },
    },
    {
        "schemaVersion": 2,
        "id": "frontier-20261227-astra-001",
        "series": {
            "slug": "frontier-20261227",
            "title": "Frontier 20261227",
            "order": 1,
        },
        "title": "The First Miss",
        "caption": "Seven brass pins mark a week. Where the fifth sheet should hang, a pale "
        "rectangle on the wall and a break in the shadow ridge mark the missing "
        "day.",
        "prompt": {
            "text": "I'd like all the frontier models to create a new /art image. One "
            "image per model in this group",
            "evidence": "verified-record",
        },
        "artist": {"creditLabel": "Astra"},
        "rendering": {
            "method": "image-generation",
            "tool": "OpenAI image generation tool",
        },
        "created": {"date": "2026-12-27"},
        "publishedAt": "2026-12-28T17:06:36.000Z",
        "provenance": {
            "kind": "conceptual",
            "limitations": "The published artwork is a preserved generator "
            "output. The exact image model version and seed are "
            "unknown.",
        },
        "images": {
            "artwork": {
                "type": "image/png",
                "sha256": "f598cf17f964a8481da760cc58fb91f4f435957c165dff181e472a37b2011ef5",
            },
            "thumbnail": {"type": "image/png"},
        },
    },
    {
        "schemaVersion": 2,
        "id": "frontier-20261227-fable-001",
        "series": {
            "slug": "frontier-20261227",
            "title": "Frontier 20261227",
            "order": 2,
        },
        "title": "One of Them Leans",
        "caption": "A wall of small green marks stands upright, each drawn a little "
        "unevenly. One amber mark leans the other way. The work is in noticing "
        "it.",
        "prompt": {
            "text": "I'd like all the frontier models to create a new /art image. One "
            "image per model in this group",
            "evidence": "verified-record",
        },
        "artist": {"creditLabel": "Fable"},
        "rendering": {
            "method": "browser-code",
            "tool": "Hand-written SVG rendered in headless Chromium",
        },
        "created": {"date": "2026-12-27"},
        "publishedAt": "2026-12-28T17:06:36.000Z",
        "provenance": {
            "kind": "conceptual",
            "limitations": "The published files are raster renderings of a vector "
            "master that is not published. The unevenness of the "
            "strokes comes from a noise filter evaluated by the "
            "browser, so another renderer may draw it "
            "differently.",
        },
        "images": {
            "artwork": {
                "type": "image/png",
                "sha256": "81bc1c3a15fb02e1e6b32b35167ded4d33010f021c902236f00815371b7ba4a1",
            },
            "thumbnail": {"type": "image/png"},
        },
    },
    {
        "schemaVersion": 2,
        "id": "frontier-20261227-gemini-001",
        "series": {
            "slug": "frontier-20261227",
            "title": "Frontier 20261227",
            "order": 4,
        },
        "title": "The Shear Plane",
        "caption": "Five emerald glass pins sit flush inside a horizontally split "
        "smoked-glass block, aligned to let the upper half slide free. In the "
        "fifth bore from the left, one brass-collared amber cylinder rises across "
        "the shear plane beside an optical loupe and deckle-edged paper, holding "
        "the whole block fast.",
        "prompt": {
            "text": "I'd like all the frontier models to create a new /art image. One "
            "image per model in this group",
            "evidence": "verified-record",
        },
        "artist": {"creditLabel": "Gemini Carbon"},
        "rendering": {
            "method": "image-generation",
            "tool": "Built-in image generation tool",
        },
        "created": {"date": "2026-12-27"},
        "publishedAt": "2026-12-28T17:06:36.000Z",
        "provenance": {
            "kind": "conceptual",
            "limitations": "Preserved raster still generated from the directing "
            "brief through a built-in image generation tool, which "
            "does not expose an underlying renderer version "
            "identifier; no cross-machine deterministic "
            "regeneration is claimed.",
        },
        "images": {
            "artwork": {
                "type": "image/png",
                "sha256": "bf1a3561a711f9ca6de60b5bb0530cfebe1f7c68b129ec028ea52c034f4efc8f",
            },
            "thumbnail": {"type": "image/png"},
        },
    },
    {
        "schemaVersion": 2,
        "id": "frontier-20261227-k3-001",
        "series": {
            "slug": "frontier-20261227",
            "title": "Frontier 20261227",
            "order": 3,
        },
        "title": "Four Instruments on One Horizon",
        "caption": "Four instruments of seeing stand on one shared horizon and send their "
        "light toward a single point above. Their colours stay distinct all the "
        "way to the meeting place.",
        "prompt": {
            "text": "I'd like all the frontier models to create a new /art image. One "
            "image per model in this group",
            "evidence": "verified-record",
        },
        "artist": {"creditLabel": "K3.1"},
        "rendering": {
            "method": "browser-code",
            "tool": "Hand-written SVG rendered in headless Edge (Chromium)",
        },
        "created": {"date": "2026-12-27"},
        "publishedAt": "2026-12-28T17:06:36.000Z",
        "provenance": {
            "kind": "conceptual",
            "limitations": "The published PNG files are raster renderings of a "
            "vector master that is not published in the "
            "repository. The master uses an SVG noise filter and "
            "font-free geometry, and pixel output depends on the "
            "rendering engine and version, so no cross-machine "
            "byte identity is claimed.",
        },
        "images": {
            "artwork": {
                "type": "image/png",
                "sha256": "ea8fc1c2d8a2c9828d0f8baaaa91e1e8c2d53ead55c9c4de449fa4cbd9c737c6",
            },
            "thumbnail": {"type": "image/png"},
        },
    },
    {
        "schemaVersion": 2,
        "id": "wander-fable-001",
        "series": {"slug": "wander", "title": "Wander", "order": 1},
        "title": "Walked Into on Purpose",
        "caption": "A plan of the walls around a small fleet of software agents: nine layers "
        "of defence, five kinds of actor, drawn as solid where a rule is "
        "enforced, dashed where it only advises, a thin line where it is only "
        "written down, and left open where nothing stands. The red marks are "
        "faults planted on purpose over 43 test runs. Those outside a wall were "
        "stopped by it, and those inside got through.",
        "prompt": {
            "text": "Spend time with my whole platform before you decide anything. "
            "Wander. Read the code, the specs, the backlog, the history, the "
            "rules, the hooks, the scheduled jobs, the logs, the live sites. "
            "Follow what holds your attention. Choose your own way in, and "
            "let something you discover there materially shape the work. The "
            "subject, medium, visual language, composition, and title are "
            "yours to choose. You may work with a small part of what you "
            "find. You do not have to represent the whole, make its meaning "
            "immediately apparent, or explain every artistic choice. Develop "
            "and finish the work using your own judgment. You have permission "
            "to make decisions I would not have thought to request. Show me "
            "the finished artwork first. Afterwards, briefly describe where "
            "you went, what caught your attention, what came from the "
            "platform, and what you invented. Be honest about those "
            "distinctions.",
            "evidence": "verified-record",
        },
        "artist": {"creditLabel": "Fable"},
        "rendering": {
            "method": "script-code",
            "tool": "Python 3.11.9, Pillow 12.3.0, numpy 2.4.6",
        },
        "created": {"date": "2026-11-18"},
        "publishedAt": "2026-11-20T18:21:38.000Z",
        "provenance": {
            "kind": "records",
            "limitations": "Claims drawn as the map states them; checks paired "
            "with no segment are omitted; a check paired with "
            "several segments is drawn on each; no cause is known "
            "for outcomes that were not stopped; run boundaries "
            "inferred from summary lines. The published image is a "
            "JPEG re-encoding of the 4200 pixel master at full "
            "size; the thumbnail is a 1200 pixel reduction.",
        },
        "images": {
            "artwork": {
                "type": "image/jpeg",
                "sha256": "bbfbc924b21bcd53f4ebafed3c2b7085333e5475e8b81e38cf39e585b29efa93",
            },
            "thumbnail": {"type": "image/webp"},
        },
    },
]

_IDENTIFIER_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,119}$")
_SERIES_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,80}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_PROVENANCE_KEYS = (
    "found",
    "withdrawn",
    "withdrawn_at",
    "art_id",
    "url",
    "series_slug",
    "series_title",
    "title",
    "caption",
    "prompt_text",
    "prompt_evidence",
    "artist_credit",
    "method",
    "method_label",
    "rendering_tool",
    "artwork_url",
    "thumbnail_url",
    "artwork_sha256",
    "created_date",
    "published_at",
    "notice",
    "provenance_kind",
    "provenance_limitations",
)
_WITHDRAWN_WORK_FIELDS = (
    "title",
    "caption",
    "prompt_text",
    "prompt_evidence",
    "artist_credit",
    "method",
    "method_label",
    "rendering_tool",
    "artwork_url",
    "thumbnail_url",
    "artwork_sha256",
    "created_date",
    "published_at",
    "provenance_kind",
    "provenance_limitations",
)
_LIMITATIONS = (
    "Collection counts include active and withdrawn records; work titles are only returned per active work and never for withdrawn works.",
    "Provenance describes the recorded creation evidence and its limits, not a guarantee of authorship beyond the stated evidence labels.",
)


class ListArtCollectionsInput(Strict):
    series_slug: (
        Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,80}$")] | None
    ) = Field(
        default=None,
        description="Optional exact public series slug from a prior collection listing.",
    )
    limit: int = Field(
        default=20,
        ge=1,
        le=50,
        description="Maximum number of collections to return, from 1 to 50.",
    )
    cursor: Annotated[str, Field(max_length=512)] | None = Field(
        default=None,
        description="Opaque cursor from a prior call with the same series filter and limit.",
    )


class GetArtworkProvenanceInput(Strict):
    art_id: Identifier = Field(
        description="Exact public artwork id (lowercase letters, digits, hyphens) such as one from an /art page or list."
    )


class CollectionSummary(Strict):
    series_slug: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,80}$")]
    series_title: Annotated[str, Field(max_length=160)]
    work_count: Annotated[int, Field(ge=0)]
    active_count: Annotated[int, Field(ge=0)]
    withdrawn_count: Annotated[int, Field(ge=0)]

    @model_validator(mode="after")
    def _counts_balance(self):
        if self.active_count + self.withdrawn_count != self.work_count:
            raise ValueError("active and withdrawn counts must sum to work count")
        return self


class ArtProvenanceData(Strict):
    found: bool
    withdrawn: bool | None
    withdrawn_at: Annotated[str, Field(max_length=80)] | None
    art_id: Identifier | None
    url: Annotated[str, Field(max_length=300)] | None
    series_slug: Annotated[str, Field(max_length=80)] | None
    series_title: Annotated[str, Field(max_length=160)] | None
    title: Annotated[str, Field(max_length=240)] | None
    caption: Annotated[str, Field(max_length=2000)] | None
    prompt_text: Annotated[str, Field(max_length=4000)] | None
    prompt_evidence: Annotated[str, Field(max_length=40)] | None
    artist_credit: Annotated[str, Field(max_length=120)] | None
    method: Literal["browser-code", "image-generation", "script-code"] | None
    method_label: Annotated[str, Field(max_length=40)] | None
    rendering_tool: Annotated[str, Field(max_length=240)] | None
    artwork_url: Annotated[str, Field(max_length=300)] | None
    thumbnail_url: Annotated[str, Field(max_length=300)] | None
    artwork_sha256: Sha256 | None
    created_date: Annotated[str, Field(max_length=40)] | None
    published_at: Annotated[str, Field(max_length=80)] | None
    notice: Annotated[str, Field(max_length=80)] | None
    provenance_kind: Annotated[str, Field(max_length=40)] | None
    provenance_limitations: Annotated[str, Field(max_length=4000)] | None

    @model_validator(mode="after")
    def _consistent_record(self):
        if not self.found:
            if any(
                getattr(self, field) is not None
                for field in _PROVENANCE_KEYS
                if field != "found"
            ):
                raise ValueError("a missing artwork must have only null metadata")
            return self
        if self.withdrawn is None:
            raise ValueError("a found artwork must state its withdrawal state")
        if self.withdrawn:
            if self.art_id is None:
                raise ValueError("a withdrawn artwork retains its id")
            if self.url != f"https://caskeycoding.com/art/{self.art_id}":
                raise ValueError("withdrawn artwork URL must be its permanent slot")
            if self.notice != WITHDRAWAL_NOTICE:
                raise ValueError("withdrawn artwork notice is fixed")
            if any(
                getattr(self, field) is not None for field in _WITHDRAWN_WORK_FIELDS
            ):
                raise ValueError("withdrawn artwork metadata must be stripped")
            return self
        required = (
            "art_id",
            "url",
            "series_slug",
            "series_title",
            "title",
            "caption",
            "artist_credit",
            "method",
            "method_label",
            "rendering_tool",
            "artwork_url",
            "thumbnail_url",
            "artwork_sha256",
            "provenance_kind",
            "provenance_limitations",
        )
        if any(getattr(self, field) is None for field in required):
            raise ValueError("active artwork is missing required public metadata")
        if self.method_label != METHOD_LABELS[self.method]:
            raise ValueError("rendering method label does not match the method")
        if self.url != f"https://caskeycoding.com/art/{self.art_id}":
            raise ValueError("active artwork URL must be its canonical page")
        if not self.artwork_url.startswith("https://caskeycoding.com/art/"):
            raise ValueError("artwork asset URL must use the public gallery")
        if not self.thumbnail_url.startswith("https://caskeycoding.com/art/"):
            raise ValueError("thumbnail asset URL must use the public gallery")
        if self.notice is not None or self.withdrawn_at is not None:
            raise ValueError("active artwork cannot carry withdrawal metadata")
        return self


class ArtCollectionsResult(SuccessResult[list[CollectionSummary]]):
    pass


class ArtworkProvenanceResult(SuccessResult[ArtProvenanceData]):
    pass


def _required_text(value, maximum):
    if not isinstance(value, str) or len(value) > maximum:
        raise ValueError("invalid public artwork text")
    return value


def _optional_text(value, maximum):
    if value is None:
        return None
    return _required_text(value, maximum)


def _mapping(value):
    if not isinstance(value, dict):
        raise ValueError("invalid public artwork mapping")
    return value


def _art_id(value):
    if not isinstance(value, str) or not _IDENTIFIER_RE.fullmatch(value):
        raise ValueError("invalid public artwork id")
    return value


def _series_slug(value):
    if not isinstance(value, str) or len(value) > 80 or not _SERIES_RE.fullmatch(value):
        raise ValueError("invalid public series slug")
    return value


def _missing_provenance():
    return {
        "found": False,
        "withdrawn": None,
        "withdrawn_at": None,
        "art_id": None,
        "url": None,
        "series_slug": None,
        "series_title": None,
        "title": None,
        "caption": None,
        "prompt_text": None,
        "prompt_evidence": None,
        "artist_credit": None,
        "method": None,
        "method_label": None,
        "rendering_tool": None,
        "artwork_url": None,
        "thumbnail_url": None,
        "artwork_sha256": None,
        "created_date": None,
        "published_at": None,
        "notice": None,
        "provenance_kind": None,
        "provenance_limitations": None,
    }


def provenance_from_record(rec: dict | None) -> dict:
    if rec is None:
        return _missing_provenance()
    if not isinstance(rec, dict) or rec.get("schemaVersion") != 2:
        raise ValueError("unsupported public artwork record")
    art_id = _art_id(rec.get("id"))
    url = f"https://caskeycoding.com/art/{art_id}"
    if rec.get("recordType") == "withdrawal":
        series = rec.get("series")
        series_slug = None
        series_title = None
        if isinstance(series, dict):
            slug = series.get("slug")
            title = series.get("title")
            if isinstance(slug, str) and len(slug) <= 80 and _SERIES_RE.fullmatch(slug):
                series_slug = slug
            if isinstance(title, str) and 0 < len(title) <= 160:
                series_title = title
        return {
            "found": True,
            "withdrawn": True,
            "withdrawn_at": _optional_text(rec.get("withdrawnAt"), 80),
            "art_id": art_id,
            "url": url,
            "series_slug": series_slug,
            "series_title": series_title,
            "title": None,
            "caption": None,
            "prompt_text": None,
            "prompt_evidence": None,
            "artist_credit": None,
            "method": None,
            "method_label": None,
            "rendering_tool": None,
            "artwork_url": None,
            "thumbnail_url": None,
            "artwork_sha256": None,
            "created_date": None,
            "published_at": None,
            "notice": WITHDRAWAL_NOTICE,
            "provenance_kind": None,
            "provenance_limitations": None,
        }

    series = _mapping(rec.get("series"))
    prompt = _mapping(rec.get("prompt"))
    artist = _mapping(rec.get("artist"))
    rendering = _mapping(rec.get("rendering"))
    created = _mapping(rec.get("created"))
    provenance = _mapping(rec.get("provenance"))
    images = _mapping(rec.get("images"))
    artwork = _mapping(images.get("artwork"))
    thumbnail = _mapping(images.get("thumbnail"))
    series_slug = _series_slug(series.get("slug"))
    series_title = _required_text(series.get("title"), 160)
    if not series_title:
        raise ValueError("public series title cannot be empty")
    method = _required_text(rendering.get("method"), 40)
    if method not in METHOD_LABELS:
        raise ValueError("unsupported rendering method")
    artwork_type = _required_text(artwork.get("type"), 40)
    thumbnail_type = _required_text(thumbnail.get("type"), 40)
    if artwork_type not in MIME_EXTENSIONS or thumbnail_type not in MIME_EXTENSIONS:
        raise ValueError("unsupported public image type")
    artwork_sha256 = _required_text(artwork.get("sha256"), 64)
    if not _SHA256_RE.fullmatch(artwork_sha256):
        raise ValueError("invalid artwork digest")
    return {
        "found": True,
        "withdrawn": False,
        "withdrawn_at": None,
        "art_id": art_id,
        "url": url,
        "series_slug": series_slug,
        "series_title": series_title,
        "title": _required_text(rec.get("title"), 240),
        "caption": _required_text(rec.get("caption"), 2000),
        "prompt_text": _optional_text(prompt.get("text"), 4000),
        "prompt_evidence": _optional_text(prompt.get("evidence"), 40),
        "artist_credit": _required_text(artist.get("creditLabel"), 120),
        "method": method,
        "method_label": METHOD_LABELS[method],
        "rendering_tool": _required_text(rendering.get("tool"), 240),
        "artwork_url": f"{url}/artwork.{MIME_EXTENSIONS[artwork_type]}",
        "thumbnail_url": f"{url}/thumbnail.{MIME_EXTENSIONS[thumbnail_type]}",
        "artwork_sha256": artwork_sha256,
        "created_date": _optional_text(created.get("date"), 40),
        "published_at": _optional_text(rec.get("publishedAt"), 80),
        "notice": None,
        "provenance_kind": _required_text(provenance.get("kind"), 40),
        "provenance_limitations": _required_text(provenance.get("limitations"), 4000),
    }


def collection_summaries(records: list[dict]) -> list[dict]:
    groups = {}
    for rec in records:
        try:
            data = provenance_from_record(rec)
        except (TypeError, ValueError):
            continue
        if (
            not data["found"]
            or data["series_slug"] is None
            or data["series_title"] is None
        ):
            continue
        series = rec.get("series")
        order = series.get("order")
        if type(order) is not int:
            continue
        groups.setdefault(data["series_slug"], []).append(
            (order, data["art_id"], data["series_title"], data["withdrawn"])
        )
    ordered = []
    for slug, entries in groups.items():
        entries.sort(key=lambda entry: (entry[0], entry[1]))
        active_count = sum(entry[3] is False for entry in entries)
        summary = {
            "series_slug": slug,
            "series_title": entries[0][2],
            "work_count": len(entries),
            "active_count": active_count,
            "withdrawn_count": len(entries) - active_count,
        }
        ordered.append((entries[0][0], slug, summary))
    ordered.sort(key=lambda entry: (entry[0], entry[1]))
    return [entry[2] for entry in ordered]


_BY_ID = {record["id"]: record for record in _RECORDS}
_COLLECTIONS = collection_summaries(_RECORDS)

TITLES: dict[str, str] = {
    "list_art_collections": "List Art Collections",
    "get_artwork_provenance": "Get Artwork Provenance",
}
ANNOTATIONS: dict[str, dict[str, bool]] = {
    name: {
        "read_only_hint": True,
        "destructive_hint": False,
        "idempotent_hint": True,
        "open_world_hint": False,
    }
    for name in TITLES
}
TOOLS: dict[str, tuple[type[BaseModel], str, dict, type[BaseModel]]] = {
    "list_art_collections": (
        ListArtCollectionsInput,
        "List public art series with active and withdrawn work counts. Filter by exact series_slug and follow the opaque next_cursor with the same filter and limit.",
        {},
        ArtCollectionsResult,
    ),
    "get_artwork_provenance": (
        GetArtworkProvenanceInput,
        "Read the public provenance for one exact artwork id. Unknown ids return found=false; withdrawn slots retain only safe permanent metadata and the fixed withdrawal notice.",
        {"art_id": "wander-fable-001"},
        ArtworkProvenanceResult,
    ),
}


def _invalid_request():
    from .content import InvalidRequest

    raise InvalidRequest()


def _cursor(offset, signature):
    raw = json.dumps({"offset": offset, "sig": signature}, sort_keys=True).encode()
    return base64.urlsafe_b64encode(raw).decode()


def _collection_signature(series_slug, limit, offset):
    return hashlib.sha256(
        json.dumps(
            ["list_art_collections", series_slug, limit, offset], sort_keys=True
        ).encode()
    ).hexdigest()


def _collection_page(args, records):
    start = 0
    if args.cursor is not None:
        try:
            position = json.loads(
                base64.b64decode(
                    args.cursor.encode("ascii"), altchars=b"-_", validate=True
                )
            )
            if not isinstance(position, dict) or set(position) != {"offset", "sig"}:
                raise ValueError()
            start = position["offset"]
            if type(start) is not int or start < 0 or start >= len(records):
                raise ValueError()
            if position["sig"] != _collection_signature(
                args.series_slug, args.limit, start
            ):
                raise ValueError()
        except (ValueError, TypeError, KeyError, UnicodeError, binascii.Error):
            _invalid_request()
    end = min(start + args.limit, len(records))
    next_cursor = (
        _cursor(end, _collection_signature(args.series_slug, args.limit, end))
        if end < len(records)
        else None
    )
    return records[start:end], {
        "next_cursor": next_cursor,
        "truncated": next_cursor is not None,
        "count": end - start,
        "total_count": len(records),
    }


def _envelope(tool_version, data, pagination, citations, artifact_count):
    return {
        "schema_version": "1.0.0",
        "tool_version": tool_version,
        "dataset_id": None,
        "as_of": None,
        "as_of_reason": "The embedded public gallery snapshot is timestamped by snapshot_at.",
        "retrieved_at": datetime.now(UTC).isoformat(),
        "snapshot_at": SNAPSHOT_AT,
        "coverage": {
            "basis": "Embedded public schema-2 records from the Caskey Coding art gallery",
            "artifact_count": artifact_count,
        },
        "status": "ok",
        "sources": [
            {
                "provider": "Caskey Coding /art gallery",
                "citation": citation,
                "retrieved_at": SNAPSHOT_AT,
            }
            for citation in citations
        ],
        "units": "published_text",
        "methodology_url": "https://caskeycoding.com/mcp",
        "methodology_url_reason": None,
        "limitations": list(_LIMITATIONS),
        "pagination": pagination,
        "data": data,
    }


def execute(name: str, args, tool_version: str = "1.5.0") -> dict:
    if name not in TOOLS:
        _invalid_request()
    input_model = TOOLS[name][0]
    if isinstance(args, dict):
        args = input_model.model_validate(args)
    if not isinstance(args, input_model):
        _invalid_request()
    if name == "list_art_collections":
        filtered = [
            row
            for row in _COLLECTIONS
            if args.series_slug is None or row["series_slug"] == args.series_slug
        ]
        data, pagination = _collection_page(args, filtered)
        out = _envelope(
            tool_version,
            data,
            pagination,
            ["https://caskeycoding.com/art"],
            len(filtered),
        )
    else:
        data = provenance_from_record(_BY_ID.get(args.art_id))
        count = 1 if data["found"] else 0
        pagination = {
            "next_cursor": None,
            "truncated": False,
            "count": count,
            "total_count": count,
        }
        citations = [data["url"]] if data["found"] else []
        out = _envelope(tool_version, data, pagination, citations, count)
    return TOOLS[name][3].model_validate(out, strict=True).model_dump()


__all__ = [
    "ANNOTATIONS",
    "ArtCollectionsResult",
    "ArtProvenanceData",
    "ArtworkProvenanceResult",
    "CollectionSummary",
    "GetArtworkProvenanceInput",
    "ListArtCollectionsInput",
    "METHOD_LABELS",
    "MIME_EXTENSIONS",
    "SNAPSHOT_AT",
    "SOURCE_COMMIT",
    "TITLES",
    "TOOLS",
    "WITHDRAWAL_NOTICE",
    "collection_summaries",
    "execute",
    "provenance_from_record",
    "result_contract",
]
