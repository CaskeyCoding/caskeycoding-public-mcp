"""Strict release-snapshot and tool argument contracts."""

from typing import Annotated, Generic, Literal, TypeVar

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    model_validator,
)

Identifier = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,119}$")]
Kind = Literal["article", "dataset", "methodology"]
MAX_ARTIFACTS = 500


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class _PagedFilter(Strict):
    kind: Kind | None = Field(
        default=None,
        description="Optional artifact kind filter: 'article', 'dataset', or 'methodology'.",
    )
    cursor: Annotated[str, Field(max_length=512)] | None = Field(
        default=None,
        description="Opaque pagination cursor returned in pagination.next_cursor from a previous call with the same filters.",
    )
    limit: Annotated[int, Field(ge=1, le=50)] = Field(
        default=10,
        description="Maximum number of items to return per page (1 to 50, default 10).",
    )


class Listing(_PagedFilter):
    sort: Literal["default", "published_desc"] = Field(
        default="default",
        description="Ordering for listed artifacts: 'default' preserves catalog order (owner guides then bundled posts and case studies); 'published_desc' orders newest published_at first with undated items last.",
    )


class Search(_PagedFilter):
    query: Annotated[
        str,
        StringConstraints(min_length=1, max_length=160),
        Field(
            description="Search query (1 to 160 characters) ranked against published titles, descriptions, section headings, and body text."
        ),
    ]


class Content(Strict):
    content_id: Annotated[
        Identifier,
        Field(
            description="Exact artifact ID (lowercase letters, digits, hyphens) from list_public_artifacts or search_public_content."
        ),
    ]
    section_id: Annotated[
        Identifier | None,
        Field(
            description="Optional section ID to return only that matching section from the artifact."
        ),
    ] = None
    cursor: Annotated[str, Field(max_length=512)] | None = Field(
        default=None,
        description="Opaque pagination cursor returned in pagination.next_cursor from a previous call with the same filters.",
    )
    limit: Annotated[int, Field(ge=1, le=50)] = Field(
        default=10,
        description="Maximum number of sections to return per page (1 to 50, default 10).",
    )


class Dataset(Strict):
    dataset_id: Annotated[
        Identifier,
        Field(
            description="Exact dataset ID discovered via list_public_artifacts(kind='dataset')."
        ),
    ]


class Methodology(Strict):
    methodology_id: Annotated[
        Identifier,
        Field(
            description="Exact methodology ID discovered via list_public_artifacts(kind='methodology')."
        ),
    ]


class Section(Strict):
    id: Identifier
    title: Annotated[str, Field(max_length=240)]
    text: Annotated[str, Field(max_length=4000)]


class DatasetField(Strict):
    name: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,79}$")]
    description: Annotated[str, Field(max_length=1000)]
    unit: Annotated[str, Field(max_length=120)]


class DatasetMetadata(Strict):
    fields: list[DatasetField]
    coverage: dict[str, str | None]
    terms: str
    status: Literal["metadata_only_held", "owner_text_only"]


class Artifact(Strict):
    id: Identifier
    title: Annotated[str, Field(max_length=240)]
    url: str
    published_at: str | None
    published_at_reason: str | None
    kind: Kind
    description: Annotated[str, Field(max_length=2000)]
    author: str
    source_name: str
    license: str
    sections: Annotated[list[Section], Field(max_length=200)]
    dataset: DatasetMetadata | None
    limitations: list[str]


class Snapshot(Strict):
    schema_version: Literal[1]
    generated_at: str
    artifacts: Annotated[list[Artifact], Field(max_length=MAX_ARTIFACTS)]


class Source(Strict):
    provider: str
    citation: str
    retrieved_at: str


class Pagination(Strict):
    next_cursor: str | None
    truncated: bool
    count: int
    total_count: Annotated[int, Field(ge=0)] | None = None


class ResultCoverage(Strict):
    basis: str
    artifact_count: int | None = None


class Envelope(Strict):
    schema_version: Literal["1.0.0"]
    tool_version: str
    dataset_id: str | None
    as_of: str | None
    as_of_reason: str | None
    retrieved_at: str
    snapshot_at: str
    coverage: ResultCoverage
    sources: list[Source]
    units: Literal["published_text"]
    methodology_url: str | None
    methodology_url_reason: str | None
    limitations: list[str]
    pagination: Pagination


class ArtifactRow(Strict):
    id: Identifier
    title: Annotated[str, Field(max_length=240)]
    description: Annotated[str, Field(max_length=2000)]
    kind: Kind
    url: str
    published_at: str | None = None
    author: str = "Eric Caskey"
    mode: Literal["published_text"]


class SearchRow(ArtifactRow):
    excerpt: Annotated[str, Field(max_length=320)]


class PublishedSection(Section):
    mode: Literal["published_text"]


class ContentData(Strict):
    id: Identifier
    title: Annotated[str, Field(max_length=240)]
    description: Annotated[str, Field(max_length=2000)] = ""
    author: str
    published_at: str | None
    published_at_reason: str | None
    url: str
    sections: Annotated[list[PublishedSection], Field(max_length=200)]
    mode: Literal["published_text"]


class MethodologyData(ContentData):
    pass


class DatasetCoverage(Strict):
    scope: str


class DatasetInfoData(Strict):
    id: Identifier
    title: Annotated[str, Field(max_length=240)]
    description: Annotated[str, Field(max_length=2000)]
    url: str
    fields: list[DatasetField]
    coverage: DatasetCoverage
    terms: str
    status: Literal["metadata_only_held", "owner_text_only"]


class FailureData(Strict):
    error: Literal["Invalid request or content unavailable"]


class FailureResult(Envelope):
    status: Literal["failed"]
    data: FailureData


Payload = TypeVar("Payload")


class SuccessResult(Envelope, Generic[Payload]):
    status: Literal["ok", "stale"]
    data: Payload


class ListingResult(SuccessResult[list[ArtifactRow]]):
    pass


class SearchResult(SuccessResult[list[SearchRow]]):
    pass


class ContentResult(SuccessResult[ContentData]):
    pass


class DatasetResult(SuccessResult[DatasetInfoData]):
    pass


class MethodologyResult(SuccessResult[MethodologyData]):
    pass


def result_contract(success_model):
    """Discriminated success/failure union shared by validation and discovery."""
    return TypeAdapter(
        Annotated[success_model | FailureResult, Field(discriminator="status")]
    )


# ---------------------------------------------------------------------------
# Signal Atlas (spec 005). The live Envelope above is unchanged; the Atlas
# answers use their own envelope with per-row units and bundle provenance.
# ---------------------------------------------------------------------------

AtlasDate = Annotated[str, StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}$")]
AtlasText = Annotated[str, StringConstraints(min_length=1)]
AtlasFamily = Literal[
    "Travel",
    "Energy prices",
    "Rates",
    "Labor",
    "Weather",
    "Storm events",
    "Public attention",
    "Federal documents",
    "Calendar",
]
AtlasView = Literal["levels", "changes"]
AtlasTerms = Literal["republish", "republish-with-attribution"]
AtlasFrequency = Literal["daily", "weekly", "monthly", "event"]
AtlasAggregation = Literal["mean", "sum", "max", "last"]
AtlasChangeRule = Literal["pct", "diff"]
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class AtlasSeam(Strict):
    date: AtlasDate
    label: AtlasText


class AtlasBundleSeries(Strict):
    """One series of the closed bundle schema 3 (scheduled-jobs bundle.schema.json)."""

    id: Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")]
    name: AtlasText
    family: AtlasFamily
    measures: AtlasText
    unit: AtlasText
    native_frequency: AtlasFrequency
    expected_obs_per_week: Literal[1, 5, 7]
    aggregation: AtlasAggregation
    change_rule: AtlasChangeRule
    provider: AtlasText
    attribution: AtlasText
    terms: AtlasTerms
    terms_url: Annotated[str, StringConstraints(pattern=r"^https://")]
    seams: list[AtlasSeam]
    start: AtlasDate
    values: Annotated[list[float | None], Field(min_length=1)]
    partial: dict[AtlasDate, Annotated[int, Field(ge=4, le=6)]]
    obs: dict[AtlasDate, Annotated[list[tuple[AtlasDate, float]], Field(min_length=1)]]


class AtlasBundle(Strict):
    bundle_schema: Literal[3] = Field(alias="schema")
    as_of: AtlasDate
    resample_rule: Literal[
        "W-SUN; daily needs >=4 obs; incomplete week dropped; gaps never filled"
    ]
    min_overlap_weeks: Literal[104]
    obs_window_weeks: Literal[104]
    series: Annotated[list[AtlasBundleSeries], Field(min_length=1)]


class AtlasReceipt(Strict):
    bundle_sha256: Sha256
    bundle_bytes: Annotated[int, Field(gt=0)]
    bundle_schema: Literal[3] = Field(alias="schema")
    as_of: AtlasDate
    series_ids: Annotated[list[Identifier], Field(min_length=1)]
    export_commit: AtlasText
    source_copy: AtlasText
    held_series: list[Identifier]
    readback_pair: Annotated[list[Identifier], Field(min_length=2, max_length=2)]


AtlasCursor = Annotated[str, Field(max_length=512)]


class AtlasListInput(Strict):
    family: AtlasFamily | None = None
    cursor: AtlasCursor | None = None
    limit: Annotated[int, Field(ge=1, le=50)] = 10


class AtlasSeriesInput(Strict):
    series_id: Identifier
    view: AtlasView = "levels"
    start: AtlasDate | None = None
    end: AtlasDate | None = None
    cursor: AtlasCursor | None = None
    limit: Annotated[int, Field(ge=1, le=500)] = 200

    @model_validator(mode="after")
    def _dates(self):
        from datetime import date

        first = date.fromisoformat(self.start) if self.start else None
        last = date.fromisoformat(self.end) if self.end else None
        if first and last and last < first:
            raise ValueError("end before start")
        return self


class AtlasCompareInput(Strict):
    series_a: Identifier
    series_b: Identifier
    view: AtlasView = "levels"
    shift: Annotated[int, Field(ge=-12, le=12)] = 0

    @model_validator(mode="after")
    def _distinct(self):
        if self.series_a == self.series_b:
            raise ValueError("same series twice")
        return self


class AtlasFreshness(Strict):
    state: Literal["current", "not_updated", "event_series"]
    last_date: AtlasDate | None
    reference_date: AtlasDate
    text: str | None


class AtlasSeriesRow(Strict):
    id: Identifier
    name: AtlasText
    family: AtlasFamily
    measures: AtlasText
    unit: AtlasText
    view_unit: AtlasText
    native_frequency: AtlasFrequency
    aggregation: AtlasAggregation
    change_rule: AtlasChangeRule
    expected_obs_per_week: Literal[1, 5, 7]
    first_week: AtlasDate
    last_value_week: AtlasDate | None
    week_count: Annotated[int, Field(ge=0)]
    gap_count: Annotated[int, Field(ge=0)]
    partial_count: Annotated[int, Field(ge=0)]
    last_observation: AtlasDate | None
    last_observation_reason: str | None
    freshness: AtlasFreshness
    stale: bool
    calendar_marker: bool
    seams: list[AtlasSeam]
    provider: AtlasText
    attribution: AtlasText
    terms: AtlasTerms
    terms_url: Annotated[str, StringConstraints(pattern=r"^https://")]


class AtlasPoint(Strict):
    week: AtlasDate
    value: float | None
    partial_obs: Annotated[int, Field(ge=4, le=6)] | None
    prev_partial_obs: Annotated[int, Field(ge=4, le=6)] | None
    partial: bool
    gap: bool
    mode: Literal["observed"]

    @model_validator(mode="after")
    def _consistent(self):
        if self.gap != (self.value is None):
            raise ValueError("gap must mark exactly the null weeks")
        if self.value is None and (
            self.partial_obs is not None or self.prev_partial_obs is not None
        ):
            raise ValueError("a null week carries no partial count")
        if self.partial != (
            self.partial_obs is not None or self.prev_partial_obs is not None
        ):
            raise ValueError("partial must follow the partial counts")
        return self


class AtlasSeriesPage(Strict):
    series: AtlasSeriesRow
    view: AtlasView
    start: AtlasDate | None
    end: AtlasDate | None
    points: Annotated[list[AtlasPoint], Field(max_length=500)]
    seams_in_page: list[AtlasSeam]


class AtlasPartialWeeks(Strict):
    k: Annotated[int, Field(ge=0)]
    n: Annotated[int, Field(ge=0)]
    text: AtlasText


class AtlasComparison(Strict):
    result: Literal["ok", "not_enough_data", "not_enough_variation"]
    r: Annotated[float, Field(ge=-1, le=1)] | None
    text: AtlasText
    overlap_count: Annotated[int, Field(ge=0)]
    min_overlap_weeks: Literal[104]
    first_week: AtlasDate | None
    last_week: AtlasDate | None
    partial_weeks: AtlasPartialWeeks | None
    view: AtlasView
    shift: Annotated[int, Field(ge=-12, le=12)]
    shift_label: AtlasText
    series: Annotated[list[AtlasSeriesRow], Field(min_length=2, max_length=2)]
    low_information: bool
    shift_caution: str | None
    mode: Literal["modeled"]

    @model_validator(mode="after")
    def _refusal_has_no_number(self):
        ok = self.result == "ok"
        if ok != (self.r is not None):
            raise ValueError("r is present exactly when the result is ok")
        if ok != (self.partial_weeks is not None):
            raise ValueError("partial weeks are present exactly when ok")
        if ok != (self.first_week is not None and self.last_week is not None):
            raise ValueError("the week range is present exactly when ok")
        if not ok and self.text != self.result.replace("_", " "):
            raise ValueError("a refusal reads its fixed text")
        if (self.shift != 0) != (self.shift_caution is not None):
            raise ValueError("the shift caution goes with a shift")
        return self


class AtlasProvenance(Strict):
    bundle_sha256: Sha256
    bundle_bytes: Annotated[int, Field(gt=0)]
    bundle_schema: Literal[3]
    snapshot_date: AtlasDate


class AtlasCoverage(Strict):
    basis: str
    series_count: Annotated[int, Field(ge=0)]
    bundle_first_week: AtlasDate
    bundle_last_week: AtlasDate
    answer_first_week: AtlasDate | None
    answer_last_week: AtlasDate | None
    answer_week_count: Annotated[int, Field(ge=0)] | None


class AtlasEnvelope(Strict):
    schema_version: Literal["1.0.0"]
    tool_version: str
    dataset_id: Literal["signal-atlas"]
    as_of: str
    as_of_reason: None
    retrieved_at: str
    snapshot_at: str
    provenance: AtlasProvenance
    coverage: AtlasCoverage
    status: Literal["ok", "stale"]
    sources: list[Source]
    units: AtlasText
    methodology_url: str | None
    methodology_url_reason: str | None
    limitations: Annotated[list[str], Field(min_length=2)]
    pagination: Pagination


class AtlasListResult(AtlasEnvelope):
    data: Annotated[list[AtlasSeriesRow], Field(max_length=50)]


class AtlasSeriesResult(AtlasEnvelope):
    data: AtlasSeriesPage


class AtlasCompareResult(AtlasEnvelope):
    data: AtlasComparison


# ---------------------------------------------------------------------------
# Catalog integration models (PUB-21 / v1.5.0 release-candidate surface).
# Kept additive alongside v1.4.1 Kind models so generated/catalog.json stays
# hash-locked while K3.1 catalog modules remain in release_state="unreleased".
# ---------------------------------------------------------------------------

CatalogKind = Literal["article", "dataset", "methodology", "lab"]


class _CatalogPagedFilter(Strict):
    kind: CatalogKind | None = Field(
        default=None,
        description="Optional artifact kind filter: 'article', 'dataset', 'methodology', or 'lab'.",
    )
    cursor: Annotated[str, Field(max_length=512)] | None = Field(
        default=None,
        description="Opaque pagination cursor returned in pagination.next_cursor from a previous call with the same filters.",
    )
    limit: Annotated[int, Field(ge=1, le=50)] = Field(
        default=10,
        description="Maximum number of items to return per page (1 to 50, default 10).",
    )


class CatalogListing(_CatalogPagedFilter):
    sort: Literal["default", "published_desc"] = Field(
        default="default",
        description="Ordering for listed artifacts: 'default' preserves catalog order (owner guides then bundled posts, case studies, and public labs); 'published_desc' orders newest published_at first with undated items last.",
    )


class CatalogSearch(_CatalogPagedFilter):
    query: Annotated[
        str,
        StringConstraints(min_length=1, max_length=160),
        Field(
            description="Search query (1 to 160 characters) ranked against published titles, descriptions, section headings, and body text."
        ),
    ]


class CatalogArtifactRow(Strict):
    id: Identifier
    title: Annotated[str, Field(max_length=240)]
    description: Annotated[str, Field(max_length=2000)]
    kind: CatalogKind
    url: str
    published_at: str | None = None
    author: str = "Eric Caskey"
    mode: Literal["published_text"]


class CatalogSearchRow(CatalogArtifactRow):
    excerpt: Annotated[str, Field(max_length=320)]


class CatalogArtifact(Strict):
    id: Identifier
    title: Annotated[str, Field(max_length=240)]
    url: str
    published_at: str | None
    published_at_reason: str | None
    kind: CatalogKind
    description: Annotated[str, Field(max_length=2000)]
    author: str
    source_name: str
    license: str
    sections: Annotated[list[Section], Field(max_length=200)]
    dataset: DatasetMetadata | None
    limitations: list[str]


class CatalogContentData(Strict):
    id: Identifier
    title: Annotated[str, Field(max_length=240)]
    description: Annotated[str, Field(max_length=2000)] = ""
    kind: CatalogKind
    author: str
    published_at: str | None
    published_at_reason: str | None
    url: str
    sections: Annotated[list[PublishedSection], Field(max_length=200)]
    mode: Literal["published_text"]


CatalogListingData = list[CatalogArtifactRow]
CatalogSearchData = list[CatalogSearchRow]


class CatalogListingResult(SuccessResult[CatalogListingData]):
    pass


class CatalogSearchResult(SuccessResult[CatalogSearchData]):
    pass


class CatalogArtifactResult(SuccessResult[CatalogContentData]):
    pass
