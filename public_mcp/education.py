"""Standard-math educational tools: a textbook equation allowlist and five calculators.

Everything here is pure, deterministic standard math. There is no network
access, no file or database read, no LLM call, no owner data and no import from
any application or finance module. The equation entries are an explicit
allowlist of standard textbook formulas; any other identifier, including
entries that exist in the broader site registry, is rejected.
"""

import base64
import hashlib
import json
import math
import random
from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .models import Envelope, Identifier, Strict, SuccessResult

ALLOWLIST_REVISION = "education-2026-12-18-v2"
SNAPSHOT_AT = "2026-11-11T00:00:00+00:00"
# id/name/latex/plain/domain are copied verbatim from the owner-authored site
# equation registry. Variables, assumptions, references and worked examples are
# authored for this public catalog. No other registry field (tags, status,
# usage pointers, notes) is carried.
REGISTRY_SOURCE = "https://caskeycoding.com/lab/equations"
ENTROPY_EXPLORER_URL = "https://caskeycoding.com/lab/entropy"
STEPS_PER_YEAR = 252
# Spec 015 initial simulation bounds: at most 1,000 paths and 252 steps.
# These caps are the only compute bound: the 10 s asyncio transport deadline
# cannot interrupt this synchronous loop. Relaxing them needs measured
# resource/cost evidence and a reviewed contract change.
MAX_PATHS = 1000
MAX_HORIZON_DAYS = 252
MAX_PATH_STEPS = MAX_PATHS * MAX_HORIZON_DAYS

IV_MIN_VOL = 1e-5
IV_MAX_VOL = 5.0
IV_MAX_ITERATIONS = 100
IV_TOLERANCE = 1e-9

MIN_BOOTSTRAP_VALUES = 2
MAX_BOOTSTRAP_VALUES = 500
MAX_BOOTSTRAP_ABS_VALUE = 1e12
MIN_BOOTSTRAP_RESAMPLES = 100
MAX_BOOTSTRAP_RESAMPLES = 2000
MAX_BOOTSTRAP_DRAWS = 500_000

MAX_ENTROPY_BUCKETS = 1000
MAX_ENTROPY_WEIGHT = 1e12
MAX_ENTROPY_TEXT_LEN = 4096

Topic = Literal["information-theory", "probability-statistics", "stochastic-processes"]

HULL = (
    "John C. Hull, Options, Futures, and Other Derivatives, 10th ed. (Pearson, 2018), "
    "chapter 15 (The Black-Scholes-Merton Model) and chapter 19 (The Greek Letters)"
)
GLASSERMAN = (
    "Paul Glasserman, Monte Carlo Methods in Financial Engineering (Springer, 2003), "
    "chapter 3 (Generating Sample Paths), geometric Brownian motion"
)
EFRON_TIBSHIRANI = (
    "Bradley Efron and Robert J. Tibshirani, An Introduction to the Bootstrap "
    "(Chapman & Hall, 1993), chapter 13 (the percentile interval)"
)
COVER_THOMAS = (
    "Thomas M. Cover and Joy A. Thomas, Elements of Information Theory, 2nd ed. "
    "(Wiley, 2006), chapter 2"
)

EQUATIONS = {
    "black-scholes": {
        "name": "Black-Scholes price + Greeks",
        "latex": "C = S_{0} N(d_{1}) - K e^{-rT} N(d_{2}), \\qquad d_{1} = \\frac{\\ln(S_{0} / K) + \\left( r + \\sigma^{2} / 2 \\right) T}{\\sigma \\sqrt{T}}, \\qquad d_{2} = d_{1} - \\sigma \\sqrt{T}",
        "plain": "Prices a stock option from the stock price, strike, time, rate, and how jumpy the stock is.",
        "domain": "stochastic-processes",
        "variables": [
            ("C", "European call value", "currency units of the spot price"),
            ("S_0", "Current price of the underlying", "currency units"),
            ("K", "Strike price", "currency units"),
            ("r", "Risk-free rate, continuously compounded", "decimal per year"),
            (
                "\\sigma",
                "Volatility of the underlying's log returns",
                "decimal per year",
            ),
            ("T", "Time to expiry", "years"),
            ("N(x)", "Standard normal cumulative distribution function", "probability"),
        ],
        "assumptions": [
            "European exercise only.",
            "The underlying follows geometric Brownian motion with constant volatility.",
            "Constant risk-free rate; frictionless market with continuous trading.",
            "The put follows from put-call parity: P = K e^{-rT} N(-d_2) - S_0 N(-d_1).",
        ],
        "reference": HULL,
        "worked_example": {
            "setup": "S_0 = 42, K = 40, r = 0.10, sigma = 0.20, T = 0.5 years (the textbook's chapter example).",
            "result": "d_1 = 0.7693, d_2 = 0.6278, call value C = 4.76, put value P = 0.81.",
        },
        "related_tool": "calculate_option_greeks",
    },
    "implied-vol-rootfind": {
        "name": "Implied volatility (bracketed root-find)",
        "latex": "\\hat{\\sigma} = \\arg\\min_{\\sigma \\in [\\sigma_{lo}, \\sigma_{hi}]} \\left\\lvert C_{BS}(\\sigma) - C_{mkt} \\right\\rvert",
        "plain": "Works backwards from an option’s market price to the level of jumpiness the market is pricing in.",
        "domain": "stochastic-processes",
        "variables": [
            ("\\hat{\\sigma}", "Implied volatility", "decimal per year"),
            (
                "C_{BS}(\\sigma)",
                "Black-Scholes value at volatility sigma",
                "currency units",
            ),
            ("C_{mkt}", "Observed option price", "currency units"),
            (
                "[\\sigma_{lo}, \\sigma_{hi}]",
                "Search bracket for the root",
                "decimal per year",
            ),
        ],
        "assumptions": [
            "The Black-Scholes value increases monotonically in sigma, so one root exists inside a valid bracket.",
            "The observed price lies between the no-arbitrage bounds for the option.",
        ],
        "reference": HULL,
        "worked_example": {
            "setup": "Observed call price 4.76 with S_0 = 42, K = 40, r = 0.10, T = 0.5; bracket [0.01, 3.0].",
            "result": "Bisection converges to sigma of about 0.20, reproducing the Black-Scholes example in reverse.",
        },
        "related_tool": "calculate_implied_volatility",
    },
    "gbm-monte-carlo": {
        "name": "Geometric Brownian motion Monte Carlo",
        "latex": "S_{t + 1} = S_{t} \\exp \\left( \\left( \\mu - \\frac{\\sigma^{2}}{2} \\right) \\Delta t + \\sigma \\sqrt{\\Delta t} \\, Z \\right), \\qquad Z \\sim N(0, 1)",
        "plain": "Simulates thousands of possible future price paths by stepping a random walk forward in time.",
        "domain": "stochastic-processes",
        "variables": [
            ("S_t", "Simulated price at step t", "currency units or index level"),
            ("\\mu", "Expected arithmetic drift", "decimal per year"),
            ("\\sigma", "Volatility of log returns", "decimal per year"),
            ("\\Delta t", "Step length", "years (1/252 for a trading day)"),
            ("Z", "Independent standard normal draw", "dimensionless"),
        ],
        "assumptions": [
            "Log returns are independent and normally distributed with constant drift and volatility.",
            "No jumps, fat tails, volatility clustering or regime changes; real markets show all of these.",
        ],
        "reference": GLASSERMAN,
        "worked_example": {
            "setup": "S_0 = 100, mu = 0.08, sigma = 0.20, Delta t = 1/252, one draw Z = 1.0.",
            "result": "S_1 = 100 exp(0.06/252 + 0.20 sqrt(1/252)) = 101.29 (rounded).",
        },
        "related_tool": "simulate_drawdowns",
    },
    "bootstrap-ci": {
        "name": "Bootstrap percentile confidence bands",
        "latex": "CI_{\\alpha} = \\left[ \\hat{\\theta}^{*}_{(\\alpha / 2)}, \\; \\hat{\\theta}^{*}_{(1 - \\alpha / 2)} \\right]",
        "plain": "Brackets an estimate between the low and high percentiles of many resampled copies of the data.",
        "domain": "probability-statistics",
        "variables": [
            (
                "\\hat{\\theta}^{*}",
                "Statistic recomputed on one resample drawn with replacement",
                "units of the statistic",
            ),
            ("\\alpha", "One minus the confidence level", "probability"),
        ],
        "assumptions": [
            "Observations are independent and identically distributed (use a block bootstrap for dependent series).",
            "The sample is large enough to represent the population's shape.",
        ],
        "reference": EFRON_TIBSHIRANI,
        "worked_example": {
            "setup": "Compute a sample mean on 1,000 resamples and sort them; alpha = 0.05.",
            "result": "The 95% band runs from the 25th to the 975th sorted resampled mean.",
        },
        "related_tool": "calculate_bootstrap_ci",
    },
    "shannon-entropy": {
        "name": "Shannon entropy (normalized)",
        "latex": "H = -\\sum_{i} p_{i} \\log_{2} p_{i}, \\qquad \\hat{H} = \\frac{H}{\\log_{2} N}",
        "plain": "Measures how evenly a total is spread across its buckets, from all-in-one to perfectly even.",
        "domain": "information-theory",
        "variables": [
            ("p_i", "Share of the total in bucket i (shares sum to 1)", "probability"),
            ("N", "Number of buckets", "count"),
            ("H", "Entropy", "bits"),
            (
                "\\hat{H}",
                "Normalized entropy, 0 (all in one bucket) to 1 (perfectly even)",
                "dimensionless",
            ),
        ],
        "assumptions": [
            "Terms with p_i = 0 contribute zero (the limit of p log p).",
            "Normalization requires N of at least 2.",
        ],
        "reference": COVER_THOMAS,
        "worked_example": {
            "setup": "Shares p = (0.5, 0.25, 0.25) across N = 3 buckets.",
            "result": "H = 1.5 bits; normalized H = 1.5 / log2(3) = 0.946.",
        },
        "related_tool": "calculate_shannon_entropy",
    },
}

ALLOWLIST_DIGEST = hashlib.sha256(
    json.dumps([ALLOWLIST_REVISION, EQUATIONS], sort_keys=True).encode()
).hexdigest()


class InvalidEducationRequest(Exception):
    pass


# ---------------------------------------------------------------------------
# Input contracts. Field descriptions and examples feed generated docs.
# ---------------------------------------------------------------------------


class EquationListing(Strict):
    """List the allowlisted standard textbook equations."""

    topic: Topic | None = Field(
        default=None,
        description="Optional math domain filter. One of information-theory, probability-statistics, stochastic-processes. Omit to list every allowlisted equation.",
        examples=["stochastic-processes"],
    )
    cursor: Annotated[str, Field(max_length=512)] | None = Field(
        default=None,
        description="Opaque cursor from a previous page's pagination.next_cursor. It only works with the same topic filter.",
    )
    limit: Annotated[int, Field(ge=1, le=50)] = Field(
        default=10, description="Page size, 1 to 50. Default 10."
    )


class EquationLookup(Strict):
    """Read one allowlisted equation."""

    equation_id: Identifier = Field(
        description="An equation ID returned by list_equations, for example black-scholes. Any ID outside the textbook allowlist is rejected.",
        examples=["black-scholes"],
    )


class OptionGreeksInput(Strict):
    """Black-Scholes-Merton inputs for one European option."""

    option_type: Literal["call", "put"] = Field(
        description="call or put. European exercise only.", examples=["call"]
    )
    spot: Annotated[float, Field(gt=0, le=1_000_000)] = Field(
        description="Current price of the underlying, in currency units. Greater than 0, at most 1,000,000.",
        examples=[42.0],
    )
    strike: Annotated[float, Field(gt=0, le=1_000_000)] = Field(
        description="Strike price, same currency units as spot. Greater than 0, at most 1,000,000.",
        examples=[40.0],
    )
    rate: Annotated[float, Field(ge=-0.05, le=0.25)] = Field(
        description="Risk-free rate as a continuously compounded annual decimal (0.05 means 5% per year). Range -0.05 to 0.25.",
        examples=[0.1],
    )
    volatility: Annotated[float, Field(ge=0.01, le=3.0)] = Field(
        description="Annualized volatility of log returns as a decimal (0.20 means 20%). Range 0.01 to 3.0.",
        examples=[0.2],
    )
    time_years: Annotated[float, Field(ge=0.001, le=30.0)] = Field(
        description="Time to expiry in years (0.5 is six months; 30 calendar days is 30/365). Range 0.001 to 30.",
        examples=[0.5],
    )
    dividend_yield: Annotated[float, Field(ge=0.0, le=0.2)] = Field(
        default=0.0,
        description="Continuous dividend yield as an annual decimal (Merton extension). Range 0 to 0.2. Default 0.",
        examples=[0.0],
    )


class DrawdownInput(Strict):
    """Seeded geometric Brownian motion drawdown simulation inputs."""

    annual_drift: Annotated[float, Field(ge=-0.5, le=0.5)] = Field(
        description="Expected arithmetic return per year as a decimal (0.07 means 7%). Range -0.5 to 0.5. This is your assumption, not an estimate the service makes.",
        examples=[0.07],
    )
    annual_volatility: Annotated[float, Field(ge=0.01, le=1.5)] = Field(
        description="Annualized volatility of log returns as a decimal (0.16 means 16%). Range 0.01 to 1.5.",
        examples=[0.16],
    )
    horizon_days: Annotated[int, Field(ge=1, le=MAX_HORIZON_DAYS)] = Field(
        description=f"Simulated trading days per path, at {STEPS_PER_YEAR} trading days per year. Range 1 to {MAX_HORIZON_DAYS} (one year).",
        examples=[252],
    )
    paths: Annotated[int, Field(ge=10, le=MAX_PATHS)] = Field(
        default=MAX_PATHS,
        description=f"Number of simulated paths. Range 10 to {MAX_PATHS}. Default {MAX_PATHS}. paths times horizon_days must not exceed {MAX_PATH_STEPS:,}.",
        examples=[1000],
    )
    seed: Annotated[int, Field(ge=0, le=2**32 - 1)] = Field(
        default=0,
        description="Random seed, 0 to 4294967295. The same inputs and seed always return the same output; change the seed to see sampling variation.",
        examples=[7],
    )

    @model_validator(mode="after")
    def bounded_compute(self):
        if self.paths * self.horizon_days > MAX_PATH_STEPS:
            raise ValueError("paths times horizon_days exceeds the compute cap")
        return self


class ImpliedVolatilityInput(Strict):
    """Black-Scholes-Merton inputs for bracketed implied volatility root-finding."""

    option_type: Literal["call", "put"] = Field(
        description="call or put. European exercise only.",
        examples=["call"],
    )
    market_price: Annotated[float, Field(gt=0, le=1_000_000)] = Field(
        description="Observed option price in the currency units of spot and strike. Greater than 0, at most 1,000,000, and strictly between the option's no-arbitrage bounds.",
        examples=[4.76],
    )
    spot: Annotated[float, Field(gt=0, le=1_000_000)] = Field(
        description="Current price of the underlying, in currency units. Greater than 0, at most 1,000,000.",
        examples=[42.0],
    )
    strike: Annotated[float, Field(gt=0, le=1_000_000)] = Field(
        description="Strike price, same currency units as spot. Greater than 0, at most 1,000,000.",
        examples=[40.0],
    )
    rate: Annotated[float, Field(ge=-0.05, le=0.25)] = Field(
        description="Risk-free rate as a continuously compounded annual decimal (0.05 means 5% per year). Range -0.05 to 0.25.",
        examples=[0.1],
    )
    time_years: Annotated[float, Field(ge=0.001, le=30.0)] = Field(
        description="Time to expiry in years (0.5 is six months). Range 0.001 to 30.",
        examples=[0.5],
    )
    dividend_yield: Annotated[float, Field(ge=0.0, le=0.2)] = Field(
        default=0.0,
        description="Continuous dividend yield as an annual decimal (Merton extension). Range 0 to 0.2. Default 0.",
        examples=[0.0],
    )
    vol_low: Annotated[float, Field(ge=IV_MIN_VOL, le=IV_MAX_VOL)] = Field(
        default=1e-4,
        description=f"Lower volatility search bound as an annual decimal. Range {IV_MIN_VOL} to {IV_MAX_VOL}. Default 0.0001.",
        examples=[0.01],
    )
    vol_high: Annotated[float, Field(ge=IV_MIN_VOL, le=IV_MAX_VOL)] = Field(
        default=IV_MAX_VOL,
        description=f"Upper volatility search bound as an annual decimal. Must exceed vol_low, at most {IV_MAX_VOL}. Default 5.0.",
        examples=[3.0],
    )

    @model_validator(mode="after")
    def valid_bracket(self):
        if self.vol_high <= self.vol_low:
            raise ValueError("vol_high must exceed vol_low")
        return self


BootstrapValue = Annotated[
    float, Field(ge=-MAX_BOOTSTRAP_ABS_VALUE, le=MAX_BOOTSTRAP_ABS_VALUE)
]


class BootstrapCIInput(Strict):
    """Nonparametric percentile bootstrap confidence interval inputs."""

    values: Annotated[
        list[BootstrapValue],
        Field(min_length=MIN_BOOTSTRAP_VALUES, max_length=MAX_BOOTSTRAP_VALUES),
    ] = Field(
        description=f"Sample observations to resample with replacement. {MIN_BOOTSTRAP_VALUES} to {MAX_BOOTSTRAP_VALUES} finite numbers, each in [-1e12, 1e12].",
        examples=[[1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0]],
    )
    statistic: Literal["mean", "median"] = Field(
        default="mean",
        description="Sample statistic recomputed on every resample: mean or median. Default mean.",
        examples=["mean"],
    )
    confidence_level: Annotated[float, Field(ge=0.5, le=0.999)] = Field(
        default=0.95,
        description="Confidence level for the two-sided percentile interval (0.95 means 95%). Range 0.5 to 0.999. Default 0.95.",
        examples=[0.95],
    )
    resamples: Annotated[
        int, Field(ge=MIN_BOOTSTRAP_RESAMPLES, le=MAX_BOOTSTRAP_RESAMPLES)
    ] = Field(
        default=1000,
        description=f"Number of bootstrap resamples. Range {MIN_BOOTSTRAP_RESAMPLES} to {MAX_BOOTSTRAP_RESAMPLES}. Default 1000. len(values) times resamples must not exceed {MAX_BOOTSTRAP_DRAWS:,}.",
        examples=[1000],
    )
    seed: Annotated[int, Field(ge=0, le=2**32 - 1)] = Field(
        default=0,
        description="Random seed, 0 to 4294967295. Same inputs and seed always return the same output; change the seed to inspect Monte Carlo variation.",
        examples=[7],
    )

    @model_validator(mode="after")
    def bounded_compute(self):
        if len(self.values) * self.resamples > MAX_BOOTSTRAP_DRAWS:
            raise ValueError("len(values) times resamples exceeds the compute cap")
        return self


NonNegativeWeight = Annotated[float, Field(ge=0.0, le=MAX_ENTROPY_WEIGHT)]


class ShannonEntropyInput(Strict):
    """Shannon entropy, normalized entropy, perplexity and optional divergence inputs."""

    weights: (
        Annotated[
            list[NonNegativeWeight],
            Field(min_length=1, max_length=MAX_ENTROPY_BUCKETS),
        ]
        | None
    ) = Field(
        default=None,
        description=f"Non-negative bucket weights or probabilities (1 to {MAX_ENTROPY_BUCKETS} numbers in [0, 1e12], positive sum). Mutually exclusive with text.",
        examples=[[0.5, 0.25, 0.25]],
    )
    text: (
        Annotated[str, Field(min_length=1, max_length=MAX_ENTROPY_TEXT_LEN)] | None
    ) = Field(
        default=None,
        description=f"Text string to tokenize into frequency buckets (1 to {MAX_ENTROPY_TEXT_LEN} characters, at most {MAX_ENTROPY_BUCKETS} distinct buckets). Mutually exclusive with weights. Never echoed in output or errors.",
    )
    tokenization: Literal["char", "word"] | None = Field(
        default=None,
        description="Text mode only: char (exact characters, default when text is provided) or word (whitespace-separated tokens). Omit in weights mode.",
    )
    unit: Literal["bits", "nats"] = Field(
        default="bits",
        description="Logarithm base for entropy and divergence: bits (base 2) or nats (base e). Default bits.",
        examples=["bits"],
    )
    reference_weights: (
        Annotated[
            list[NonNegativeWeight],
            Field(min_length=1, max_length=MAX_ENTROPY_BUCKETS),
        ]
        | None
    ) = Field(
        default=None,
        description="Weights mode only: optional reference distribution Q with the same length as weights, positive sum, and positive weight wherever weights is positive.",
    )
    outcome_index: Annotated[int, Field(ge=0, lt=MAX_ENTROPY_BUCKETS)] | None = Field(
        default=None,
        description="Weights mode only: optional 0-based bucket index with positive weight to report outcome probability and surprisal.",
    )

    @model_validator(mode="after")
    def validate_mode_and_support(self):
        if (self.weights is None) == (self.text is None):
            raise ValueError("provide exactly one of weights or text")
        if self.weights is not None:
            if self.tokenization is not None:
                raise ValueError("tokenization is only valid with text")
            total = math.fsum(self.weights)
            if not math.isfinite(total) or total <= 0.0:
                raise ValueError("weights must sum to a positive finite value")
            if self.reference_weights is not None:
                if len(self.reference_weights) != len(self.weights):
                    raise ValueError("reference_weights must match weights length")
                ref_total = math.fsum(self.reference_weights)
                if not math.isfinite(ref_total) or ref_total <= 0.0:
                    raise ValueError(
                        "reference_weights must sum to a positive finite value"
                    )
                if any(
                    w > 0.0 and r <= 0.0
                    for w, r in zip(self.weights, self.reference_weights, strict=True)
                ):
                    raise ValueError(
                        "reference_weights must be positive wherever weights is positive"
                    )
            if self.outcome_index is not None:
                if self.outcome_index >= len(self.weights):
                    raise ValueError("outcome_index out of range")
                if self.weights[self.outcome_index] <= 0.0:
                    raise ValueError(
                        "outcome_index must select a bucket with positive weight"
                    )
        else:
            if self.reference_weights is not None:
                raise ValueError("reference_weights is only valid with weights")
            if self.outcome_index is not None:
                raise ValueError("outcome_index is only valid with weights")
        return self


# ---------------------------------------------------------------------------
# Output contracts
# ---------------------------------------------------------------------------


class EquationRow(Strict):
    id: Identifier
    name: Annotated[str, Field(max_length=240)]
    plain: Annotated[str, Field(max_length=400)]
    domain: Topic
    mode: Literal["published_text"]


class EquationVariable(Strict):
    symbol: Annotated[str, Field(max_length=80)]
    meaning: Annotated[str, Field(max_length=240)]
    unit: Annotated[str, Field(max_length=120)]


class WorkedExample(Strict):
    setup: Annotated[str, Field(max_length=400)]
    result: Annotated[str, Field(max_length=400)]


class EquationData(Strict):
    id: Identifier
    name: Annotated[str, Field(max_length=240)]
    latex: Annotated[str, Field(max_length=1000)]
    plain: Annotated[str, Field(max_length=400)]
    domain: Topic
    variables: list[EquationVariable]
    assumptions: list[Annotated[str, Field(max_length=400)]]
    reference: Annotated[str, Field(max_length=400)]
    worked_example: WorkedExample
    related_tool: (
        Literal[
            "calculate_option_greeks",
            "calculate_implied_volatility",
            "simulate_drawdowns",
            "calculate_bootstrap_ci",
            "calculate_shannon_entropy",
        ]
        | None
    )
    mode: Literal["published_text"]


class GreeksData(Strict):
    inputs: OptionGreeksInput
    model: Literal["black-scholes-merton"]
    equation_id: Literal["black-scholes"]
    price: float
    d1: float
    d2: float
    delta: float
    gamma: float
    vega_per_unit_vol: float
    vega_per_vol_point: float
    theta_per_year: float
    theta_per_calendar_day: float
    rho_per_unit_rate: float
    rho_per_percent_point: float
    conventions: list[str]
    assumptions: list[str]
    mode: Literal["modeled"]


class DrawdownQuantiles(Strict):
    mean: float
    p05: float
    p25: float
    p50: float
    p75: float
    p95: float
    worst: float


class DrawdownExceedance(Strict):
    at_least_10pct: float
    at_least_20pct: float
    at_least_30pct: float
    at_least_50pct: float


class TerminalReturn(Strict):
    p05: float
    p50: float
    p95: float


class DrawdownData(Strict):
    inputs: DrawdownInput
    method: Literal["gbm"]
    equation_id: Literal["gbm-monte-carlo"]
    steps_per_year: Literal[252]
    label: Literal["simulation, not a forecast"]
    max_drawdown: DrawdownQuantiles
    probability_max_drawdown: DrawdownExceedance
    terminal_return: TerminalReturn
    conventions: list[str]
    assumptions: list[str]
    mode: Literal["simulated"]


class ImpliedVolatilityData(Strict):
    equation_id: Literal["implied-vol-rootfind"]
    model: Literal["black-scholes-merton"]
    inputs: ImpliedVolatilityInput
    implied_volatility: float
    model_price: float
    pricing_error: float
    iterations: int
    converged: bool
    vega_per_vol_point: float
    conventions: list[str]
    assumptions: list[str]
    mode: Literal["modeled"]


class BootstrapCIData(Strict):
    equation_id: Literal["bootstrap-ci"]
    sample_size: int
    statistic: Literal["mean", "median"]
    confidence_level: float
    resamples: int
    seed: int
    point_estimate: float
    ci_low: float
    ci_high: float
    bootstrap_mean: float
    bootstrap_se: float
    label: Literal["resampled estimate, not a population guarantee"]
    conventions: list[str]
    assumptions: list[str]
    mode: Literal["modeled"]


class ShannonEntropyData(Strict):
    input_mode: Literal["weights", "text_char", "text_word"]
    unit: Literal["bits", "nats"]
    equation_id: Literal["shannon-entropy"]
    bucket_count: int
    nonzero_bucket_count: int
    total_weight: float
    entropy: float
    max_entropy: float
    normalized_entropy: float | None
    normalized_entropy_reason: str | None
    perplexity: float
    kl_from_uniform: float
    outcome_probability: float | None
    outcome_surprisal: float | None
    reference_cross_entropy: float | None
    reference_kl_divergence: float | None
    reference_outcome_surprisal: float | None
    conventions: list[str]
    assumptions: list[str]
    mode: Literal["modeled"]


class EquationListResult(SuccessResult[list[EquationRow]]):
    pass


class EquationResult(SuccessResult[EquationData]):
    pass


class ModeledEnvelope(Envelope):
    units: Literal["modeled"]


class SimulatedEnvelope(Envelope):
    units: Literal["simulated"]


class GreeksResult(ModeledEnvelope):
    status: Literal["ok"]
    data: GreeksData


class DrawdownResult(SimulatedEnvelope):
    status: Literal["ok"]
    data: DrawdownData


class ImpliedVolatilityResult(ModeledEnvelope):
    status: Literal["ok"]
    data: ImpliedVolatilityData


class BootstrapCIResult(ModeledEnvelope):
    status: Literal["ok"]
    data: BootstrapCIData


class ShannonEntropyResult(ModeledEnvelope):
    status: Literal["ok"]
    data: ShannonEntropyData


# ---------------------------------------------------------------------------
# Tool descriptions (the generated catalog and tools/list show these verbatim)
# ---------------------------------------------------------------------------

TITLES = {
    "list_equations": "List Equations",
    "get_equation": "Get Equation",
    "calculate_option_greeks": "Calculate Option Greeks",
    "simulate_drawdowns": "Simulate Drawdowns",
    "calculate_implied_volatility": "Calculate Implied Volatility",
    "calculate_bootstrap_ci": "Calculate Bootstrap CI",
    "calculate_shannon_entropy": "Calculate Shannon Entropy",
}

DESCRIPTIONS = {
    "list_equations": (
        "List standard textbook equations from an explicit public allowlist "
        "(Black-Scholes, implied volatility, geometric Brownian motion, bootstrap "
        "percentile bands, Shannon entropy). Each row gives the id, name, a "
        "one-sentence plain-English summary and the math domain. Optional topic "
        "filter (information-theory, probability-statistics, stochastic-processes); "
        "limit 1 to 50, default 10; follow pagination.next_cursor for more. "
        "Proprietary or private formulas are never listed. "
        'Example: {"topic": "stochastic-processes"} returns black-scholes, '
        "implied-vol-rootfind and gbm-monte-carlo."
    ),
    "get_equation": (
        "Read one allowlisted textbook equation: LaTeX formula, plain-English "
        "summary, every variable with its meaning and unit, modeling assumptions, "
        "a textbook reference and a worked example with numbers. Pass an "
        "equation_id from list_equations; unknown or non-allowlisted IDs return the "
        "standard failure result. "
        'Example: {"equation_id": "black-scholes"} returns the call formula and '
        "the worked example S_0=42, K=40, r=0.10, sigma=0.20, T=0.5 giving call 4.76 "
        "and put 0.81."
    ),
    "calculate_option_greeks": (
        "Price one European option with the standard Black-Scholes-Merton formula "
        "(Hull, Options, Futures, and Other Derivatives) and return the value plus "
        "delta, gamma, vega, theta and rho with explicit units. Inputs: option_type "
        "(call or put), spot and strike (currency units, above 0 and at most "
        "1,000,000), rate (continuously compounded annual decimal, -0.05 to 0.25), "
        "volatility (annual decimal, 0.01 to 3.0), time_years (0.001 to 30) and "
        "optional dividend_yield (continuous annual decimal, 0 to 0.2). Conventions: "
        "vega and rho are given per 1.00 change and per 1 percentage point; theta is "
        "per year and per calendar day (divide by 365). Assumes constant volatility "
        "and rates, lognormal prices and European exercise; this is a textbook model, "
        "not a market quote or advice. "
        'Example: {"option_type": "call", "spot": 42, "strike": 40, "rate": 0.1, '
        '"volatility": 0.2, "time_years": 0.5} returns price 4.76 and delta 0.779.'
    ),
    "simulate_drawdowns": (
        "Simulate the distribution of maximum drawdown (largest peak-to-trough "
        "decline, as a positive fraction) under seeded geometric Brownian motion. "
        "You choose every assumption: annual_drift (decimal, -0.5 to 0.5), "
        "annual_volatility (decimal, 0.01 to 1.5), horizon_days (trading days at "
        f"252 per year, 1 to {MAX_HORIZON_DAYS}, so at most one year), paths (10 to "
        f"{MAX_PATHS}, default {MAX_PATHS}) and seed (0 to 4294967295, default 0). Compute cap: paths times "
        f"horizon_days at most {MAX_PATH_STEPS:,}. Returns max drawdown mean, "
        "percentiles and worst path, the probability of drawdowns of at least 10, 20, "
        "30 and 50 percent, and terminal-return percentiles. Same inputs and seed "
        "give the same output. Labeled simulation, not a forecast: GBM has no fat "
        "tails, jumps or volatility clustering, so real drawdowns are usually worse. "
        'Example: {"annual_drift": 0.07, "annual_volatility": 0.16, '
        '"horizon_days": 252, "paths": 200, "seed": 7}.'
    ),
    "calculate_implied_volatility": (
        "Invert the Black-Scholes-Merton formula (Hull, chapters 15 and 19) by "
        "deterministic bracketed bisection to solve for the annualized implied "
        "volatility matching an observed European option price. Inputs: option_type "
        "(call or put), market_price, spot and strike (currency units, above 0 and at "
        "most 1,000,000), rate (-0.05 to 0.25), time_years (0.001 to 30), optional "
        "dividend_yield (0 to 0.2, default 0), and search bracket vol_low (1e-5 to "
        "5.0, default 0.0001) to vol_high (above vol_low, at most 5.0, default 5.0). "
        "Prices outside no-arbitrage bounds or outside [BS(vol_low), BS(vol_high)] "
        "return the standard failure result. Returns implied_volatility, model_price, "
        "pricing_error, iterations, converged and vega_per_vol_point; textbook model, "
        "not a market quote or advice. "
        'Example: {"option_type": "call", "market_price": 4.76, "spot": 42, '
        '"strike": 40, "rate": 0.1, "time_years": 0.5, "vol_low": 0.01, '
        '"vol_high": 3.0} converges to implied_volatility near 0.20.'
    ),
    "calculate_bootstrap_ci": (
        "Compute a nonparametric percentile bootstrap confidence interval (Efron and "
        "Tibshirani, chapter 13) for a sample mean or median via deterministic seeded "
        f"resampling. Inputs: values ({MIN_BOOTSTRAP_VALUES} to {MAX_BOOTSTRAP_VALUES} "
        "finite numbers in [-1e12, 1e12]), statistic (mean or median, default mean), "
        "confidence_level (0.5 to 0.999, default 0.95), resamples "
        f"({MIN_BOOTSTRAP_RESAMPLES} to {MAX_BOOTSTRAP_RESAMPLES}, default 1000), "
        f"and seed (0 to 4294967295, default 0). Compute cap: len(values) times "
        f"resamples at most {MAX_BOOTSTRAP_DRAWS:,}. Returns point_estimate, ci_low, "
        "ci_high, bootstrap_mean and bootstrap_se rounded to 6 decimals. Labeled "
        "resampled estimate, not a population guarantee: assumes i.i.d. observations. "
        'Example: {"values": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10], "statistic": "mean", '
        '"confidence_level": 0.95, "resamples": 1000, "seed": 7}.'
    ),
    "calculate_shannon_entropy": (
        "Compute Shannon entropy, normalized entropy, perplexity and KL divergence "
        "from uniform (Cover and Thomas, chapter 2) for either a non-negative weight "
        f"vector (1 to {MAX_ENTROPY_BUCKETS} numbers in [0, 1e12], positive sum) or a "
        f"text string (1 to {MAX_ENTROPY_TEXT_LEN} characters tokenized by char or "
        f"word into at most {MAX_ENTROPY_BUCKETS} distinct buckets; raw text is never "
        "echoed). Choose unit bits (base 2, default) or nats (base e). In weights "
        "mode, optional reference_weights computes cross-entropy and KL divergence "
        "D_KL(P || Q) when Q supports P, and optional outcome_index reports that "
        "bucket's probability and surprisal. Normalized entropy is null with a reason "
        "when bucket_count is 1. "
        'Example: {"weights": [0.5, 0.25, 0.25], "unit": "bits"} returns entropy 1.5 '
        "bits and normalized_entropy near 0.946395."
    ),
}

EXAMPLES = {
    "list_equations": {"topic": "stochastic-processes"},
    "get_equation": {"equation_id": "black-scholes"},
    "calculate_option_greeks": {
        "option_type": "call",
        "spot": 42.0,
        "strike": 40.0,
        "rate": 0.1,
        "volatility": 0.2,
        "time_years": 0.5,
    },
    "simulate_drawdowns": {
        "annual_drift": 0.07,
        "annual_volatility": 0.16,
        "horizon_days": 252,
        "paths": 200,
        "seed": 7,
    },
    "calculate_implied_volatility": {
        "option_type": "call",
        "market_price": 4.76,
        "spot": 42.0,
        "strike": 40.0,
        "rate": 0.1,
        "time_years": 0.5,
        "vol_low": 0.01,
        "vol_high": 3.0,
    },
    "calculate_bootstrap_ci": {
        "values": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0],
        "statistic": "mean",
        "confidence_level": 0.95,
        "resamples": 1000,
        "seed": 7,
    },
    "calculate_shannon_entropy": {
        "weights": [0.5, 0.25, 0.25],
        "unit": "bits",
    },
}

# name -> (input model, description, example, success result model)
TOOLS = {
    "list_equations": (
        EquationListing,
        DESCRIPTIONS["list_equations"],
        EXAMPLES["list_equations"],
        EquationListResult,
    ),
    "get_equation": (
        EquationLookup,
        DESCRIPTIONS["get_equation"],
        EXAMPLES["get_equation"],
        EquationResult,
    ),
    "calculate_option_greeks": (
        OptionGreeksInput,
        DESCRIPTIONS["calculate_option_greeks"],
        EXAMPLES["calculate_option_greeks"],
        GreeksResult,
    ),
    "simulate_drawdowns": (
        DrawdownInput,
        DESCRIPTIONS["simulate_drawdowns"],
        EXAMPLES["simulate_drawdowns"],
        DrawdownResult,
    ),
    "calculate_implied_volatility": (
        ImpliedVolatilityInput,
        DESCRIPTIONS["calculate_implied_volatility"],
        EXAMPLES["calculate_implied_volatility"],
        ImpliedVolatilityResult,
    ),
    "calculate_bootstrap_ci": (
        BootstrapCIInput,
        DESCRIPTIONS["calculate_bootstrap_ci"],
        EXAMPLES["calculate_bootstrap_ci"],
        BootstrapCIResult,
    ),
    "calculate_shannon_entropy": (
        ShannonEntropyInput,
        DESCRIPTIONS["calculate_shannon_entropy"],
        EXAMPLES["calculate_shannon_entropy"],
        ShannonEntropyResult,
    ),
}


# ---------------------------------------------------------------------------
# Math
# ---------------------------------------------------------------------------


def norm_cdf(x):
    return 0.5 * math.erfc(-x / math.sqrt(2.0))


SMALLEST_NORMAL = 2.2250738585072014e-308
LOG_LARGEST_FLOAT = math.log(1.7976931348623157e308)
LOG_SQRT_2PI = 0.5 * math.log(2.0 * math.pi)


def exp_or_inf(x):
    """exp(x), or inf when the value is beyond the float range."""
    return math.exp(x) if x < LOG_LARGEST_FLOAT else math.inf


def log_moneyness(spot, strike):
    """ln(S / K) at every admitted pair.

    The quotient is correctly rounded while it is a normal float, so its log
    is the most accurate form there. At the extremes (spot 1,000,000 over
    strike 5e-324, or the reverse) it overflows or loses its digits, and
    ln(S) - ln(K) stays finite and accurate.
    """
    ratio = spot / strike
    if SMALLEST_NORMAL <= ratio <= 1.7976931348623157e308:
        return math.log(ratio)
    return math.log(spot) - math.log(strike)


def black_scholes(
    option_type, spot, strike, rate, volatility, time_years, dividend_yield=0.0
):
    """Black-Scholes-Merton value and Greeks (Hull, chapters 15 and 19)."""
    root_t = math.sqrt(time_years)
    d1 = (
        log_moneyness(spot, strike)
        + (rate - dividend_yield + 0.5 * volatility * volatility) * time_years
    ) / (volatility * root_t)
    d2 = d1 - volatility * root_t
    disc_r = math.exp(-rate * time_years)
    disc_q = math.exp(-dividend_yield * time_years)
    # Gamma, vega and the decay term carry exp(-qT) phi(d1). They are
    # evaluated in log space: phi(d1) leaves the float range long before
    # these products do, and dividing a rounded density by a tiny spot
    # would misstate gamma. A gamma beyond the float range is inf, which
    # execute() turns into the standard failure.
    log_density = -dividend_yield * time_years - 0.5 * d1 * d1 - LOG_SQRT_2PI
    log_spot = math.log(spot)
    gamma = exp_or_inf(log_density - math.log(volatility * root_t) - log_spot)
    vega = exp_or_inf(log_density + log_spot + math.log(root_t))
    decay = -exp_or_inf(log_density + log_spot + math.log(volatility / (2.0 * root_t)))
    if option_type == "call":
        # Deep out of the money both terms fall below the float range and
        # their difference can round below zero; a European value is never
        # below max(0, discounted intrinsic), so rounding is clamped there.
        price = max(
            spot * disc_q * norm_cdf(d1) - strike * disc_r * norm_cdf(d2),
            spot * disc_q - strike * disc_r,
            0.0,
        )
        delta = disc_q * norm_cdf(d1)
        theta = (
            decay
            - rate * strike * disc_r * norm_cdf(d2)
            + dividend_yield * spot * disc_q * norm_cdf(d1)
        )
        rho = strike * time_years * disc_r * norm_cdf(d2)
    else:
        price = max(
            strike * disc_r * norm_cdf(-d2) - spot * disc_q * norm_cdf(-d1),
            strike * disc_r - spot * disc_q,
            0.0,
        )
        delta = -disc_q * norm_cdf(-d1)
        theta = (
            decay
            + rate * strike * disc_r * norm_cdf(-d2)
            - dividend_yield * spot * disc_q * norm_cdf(-d1)
        )
        rho = -strike * time_years * disc_r * norm_cdf(-d2)
    return {
        "price": price,
        "d1": d1,
        "d2": d2,
        "delta": delta,
        "gamma": gamma,
        "vega": vega,
        "theta": theta,
        "rho": rho,
    }


def quantile(ordered, q):
    """Linear interpolation between closest ranks (Hyndman-Fan type 7)."""
    position = (len(ordered) - 1) * q
    low = math.floor(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def simulate(annual_drift, annual_volatility, horizon_days, paths, seed):
    """Seeded GBM paths; returns sorted max drawdowns and terminal simple returns."""
    rng = random.Random(seed)
    dt = 1.0 / STEPS_PER_YEAR
    step_mean = (annual_drift - 0.5 * annual_volatility * annual_volatility) * dt
    step_scale = annual_volatility * math.sqrt(dt)
    gauss = rng.gauss
    drawdowns = []
    terminal = []
    for _ in range(paths):
        level = 0.0
        peak = 0.0
        deepest = 0.0
        for _ in range(horizon_days):
            level += step_mean + step_scale * gauss(0.0, 1.0)
            if level > peak:
                peak = level
            elif level - peak < deepest:
                deepest = level - peak
        drawdowns.append(0.0 - math.expm1(deepest))
        terminal.append(math.expm1(level))
    return sorted(drawdowns), sorted(terminal)


def implied_volatility(
    option_type,
    market_price,
    spot,
    strike,
    rate,
    time_years,
    dividend_yield=0.0,
    vol_low=1e-4,
    vol_high=IV_MAX_VOL,
):
    """Invert Black-Scholes-Merton price via deterministic bracketed bisection."""
    disc_q = math.exp(-dividend_yield * time_years)
    disc_r = math.exp(-rate * time_years)
    if option_type == "call":
        lower_bound = max(0.0, spot * disc_q - strike * disc_r)
        upper_bound = spot * disc_q
    else:
        lower_bound = max(0.0, strike * disc_r - spot * disc_q)
        upper_bound = strike * disc_r
    if not (lower_bound < market_price < upper_bound):
        raise InvalidEducationRequest()

    low_eval = black_scholes(
        option_type, spot, strike, rate, vol_low, time_years, dividend_yield
    )
    high_eval = black_scholes(
        option_type, spot, strike, rate, vol_high, time_years, dividend_yield
    )
    price_low = _finite(low_eval["price"])
    price_high = _finite(high_eval["price"])
    if market_price < price_low or market_price > price_high or price_high <= price_low:
        raise InvalidEducationRequest()

    if market_price == price_low:
        return {
            "implied_volatility": vol_low,
            "model_price": price_low,
            "pricing_error": 0.0,
            "iterations": 0,
            "converged": True,
            "vega": _finite(low_eval["vega"]),
        }
    if market_price == price_high:
        return {
            "implied_volatility": vol_high,
            "model_price": price_high,
            "pricing_error": 0.0,
            "iterations": 0,
            "converged": True,
            "vega": _finite(high_eval["vega"]),
        }

    lo, hi = vol_low, vol_high
    mid = 0.5 * (lo + hi)
    mid_eval = low_eval
    price = price_low
    err = price - market_price
    iterations = 0
    converged = False
    for iteration in range(1, IV_MAX_ITERATIONS + 1):
        mid = 0.5 * (lo + hi)
        if mid == lo or mid == hi:
            converged = True
            break
        mid_eval = black_scholes(
            option_type, spot, strike, rate, mid, time_years, dividend_yield
        )
        price = _finite(mid_eval["price"])
        err = price - market_price
        iterations = iteration
        if abs(err) <= IV_TOLERANCE or (hi - lo) <= 1e-12:
            converged = True
            break
        if price < market_price:
            lo = mid
        else:
            hi = mid

    return {
        "implied_volatility": _finite(mid),
        "model_price": _finite(price),
        "pricing_error": _finite(err),
        "iterations": iterations,
        "converged": converged,
        "vega": _finite(mid_eval["vega"]),
    }


def _median(ordered):
    mid = len(ordered) // 2
    if len(ordered) % 2 == 1:
        return ordered[mid]
    return 0.5 * (ordered[mid - 1] + ordered[mid])


def bootstrap_ci(values, statistic, confidence_level, resamples, seed):
    """Nonparametric percentile bootstrap confidence interval (Efron & Tibshirani ch. 13)."""
    n = len(values)
    rng = random.Random(seed)
    choices = rng.choices
    if statistic == "mean":
        point_estimate = math.fsum(values) / n
        estimates = sorted(
            math.fsum(choices(values, k=n)) / n for _ in range(resamples)
        )
    else:
        point_estimate = _median(sorted(values))
        estimates = sorted(
            _median(sorted(choices(values, k=n))) for _ in range(resamples)
        )
    alpha = 1.0 - confidence_level
    ci_low = quantile(estimates, 0.5 * alpha)
    ci_high = quantile(estimates, 1.0 - 0.5 * alpha)
    bootstrap_mean = math.fsum(estimates) / resamples
    variance = math.fsum((x - bootstrap_mean) ** 2 for x in estimates) / (resamples - 1)
    bootstrap_se = math.sqrt(max(0.0, variance))
    return {
        "point_estimate": point_estimate,
        "ci_low": ci_low,
        "ci_high": ci_high,
        "bootstrap_mean": bootstrap_mean,
        "bootstrap_se": bootstrap_se,
    }


def _clean_nonneg(value):
    value = _finite(value)
    return 0.0 if value <= 0.0 else value


def _log_prob(weight, total, unit):
    ratio = weight / total
    if ratio > 0.0:
        return math.log2(ratio) if unit == "bits" else math.log(ratio)
    ln_p = math.log(weight) - math.log(total)
    return ln_p / math.log(2.0) if unit == "bits" else ln_p


def _tokenize_entropy_text(text, tokenization):
    """Count character or whitespace-word frequencies without retaining raw text."""
    mode = tokenization or "char"
    counts: dict[str, int] = {}
    if mode == "char":
        for ch in text:
            counts[ch] = counts.get(ch, 0) + 1
            if len(counts) > MAX_ENTROPY_BUCKETS:
                raise InvalidEducationRequest()
        input_mode = "text_char"
    else:
        tokens = text.split()
        if not tokens:
            raise InvalidEducationRequest()
        for token in tokens:
            counts[token] = counts.get(token, 0) + 1
            if len(counts) > MAX_ENTROPY_BUCKETS:
                raise InvalidEducationRequest()
        input_mode = "text_word"
    return input_mode, [float(count) for count in counts.values()]


def shannon_entropy(weights, unit="bits", reference_weights=None, outcome_index=None):
    """Shannon entropy, normalized entropy, perplexity and optional divergences (Cover & Thomas ch. 2)."""
    bucket_count = len(weights)
    total_weight = _finite(math.fsum(weights))
    if total_weight <= 0.0:
        raise InvalidEducationRequest()
    nonzero_bucket_count = sum(1 for w in weights if w > 0.0)
    probs = [w / total_weight for w in weights]
    log_fn = math.log2 if unit == "bits" else math.log

    entropy = _clean_nonneg(
        math.fsum(
            -p * _log_prob(w, total_weight, unit)
            for w, p in zip(weights, probs, strict=True)
            if w > 0.0 and p > 0.0
        )
    )
    max_entropy = _clean_nonneg(log_fn(bucket_count))
    if bucket_count == 1:
        normalized_entropy = None
        normalized_entropy_reason = (
            "Normalization requires at least 2 buckets because log(1) is 0"
        )
    else:
        normalized_entropy = min(1.0, _clean_nonneg(entropy / max_entropy))
        normalized_entropy_reason = None
    perplexity = _finite(2.0**entropy if unit == "bits" else math.exp(entropy))
    kl_from_uniform = _clean_nonneg(max_entropy - entropy)

    outcome_probability = None
    outcome_surprisal = None
    if outcome_index is not None:
        outcome_probability = _finite(probs[outcome_index])
        outcome_surprisal = _clean_nonneg(
            -_log_prob(weights[outcome_index], total_weight, unit)
        )

    reference_cross_entropy = None
    reference_kl_divergence = None
    reference_outcome_surprisal = None
    if reference_weights is not None:
        ref_total = _finite(math.fsum(reference_weights))
        if ref_total <= 0.0:
            raise InvalidEducationRequest()
        cross_terms = []
        kl_terms = []
        for w, p, r in zip(weights, probs, reference_weights, strict=True):
            if w > 0.0:
                if r <= 0.0:
                    raise InvalidEducationRequest()
                log_q = _log_prob(r, ref_total, unit)
                if p > 0.0:
                    log_p = _log_prob(w, total_weight, unit)
                    cross_terms.append(-p * log_q)
                    kl_terms.append(p * (log_p - log_q))
        reference_cross_entropy = _clean_nonneg(math.fsum(cross_terms))
        reference_kl_divergence = _clean_nonneg(math.fsum(kl_terms))
        if outcome_index is not None:
            reference_outcome_surprisal = _clean_nonneg(
                -_log_prob(reference_weights[outcome_index], ref_total, unit)
            )

    return {
        "bucket_count": bucket_count,
        "nonzero_bucket_count": nonzero_bucket_count,
        "total_weight": total_weight,
        "entropy": entropy,
        "max_entropy": max_entropy,
        "normalized_entropy": normalized_entropy,
        "normalized_entropy_reason": normalized_entropy_reason,
        "perplexity": perplexity,
        "kl_from_uniform": kl_from_uniform,
        "outcome_probability": outcome_probability,
        "outcome_surprisal": outcome_surprisal,
        "reference_cross_entropy": reference_cross_entropy,
        "reference_kl_divergence": reference_kl_divergence,
        "reference_outcome_surprisal": reference_outcome_surprisal,
    }


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------


def _finite(value):
    if not math.isfinite(value):
        raise InvalidEducationRequest()
    return value


def _round(value):
    rounded = round(_finite(value), 6)
    return 0.0 if rounded == 0.0 else rounded


def _page(name, args, records, tool_version):
    # Bound to tool, version, allowlist and filter (spec 015 cursors).
    filters = args.model_dump(exclude={"cursor", "limit"})
    signature = hashlib.sha256(
        json.dumps(
            [name, tool_version, ALLOWLIST_DIGEST, filters], sort_keys=True
        ).encode()
    ).hexdigest()
    start = 0
    if args.cursor:
        try:
            position = json.loads(base64.urlsafe_b64decode(args.cursor.encode()))
            if set(position) != {"offset", "filter"} or position["filter"] != signature:
                raise ValueError()
            start = position["offset"]
            if type(start) is not int or start < 0 or start >= len(records):
                raise ValueError()
        except (ValueError, TypeError, KeyError, UnicodeError):
            raise InvalidEducationRequest() from None
    end = min(start + args.limit, len(records))
    cursor = None
    if end < len(records):
        cursor = base64.urlsafe_b64encode(
            json.dumps({"offset": end, "filter": signature}).encode()
        ).decode()
    return records[start:end], {
        "next_cursor": cursor,
        "truncated": cursor is not None,
        "count": end - start,
    }


def _envelope(units, basis, sources, limitations, as_of_reason):
    return {
        "schema_version": "1.0.0",
        "tool_version": "1.0.0",
        "dataset_id": None,
        "as_of": None,
        "as_of_reason": as_of_reason,
        "retrieved_at": datetime.now(UTC).isoformat(),
        "snapshot_at": SNAPSHOT_AT,
        "coverage": {"basis": basis},
        "status": "ok",
        "sources": [
            {"provider": provider, "citation": citation, "retrieved_at": SNAPSHOT_AT}
            for provider, citation in sources
        ],
        "units": units,
        "methodology_url": None,
        "methodology_url_reason": "The formula, conventions and assumptions are returned in data",
        "limitations": limitations,
    }


def _equation_row(identifier):
    entry = EQUATIONS[identifier]
    return {
        "id": identifier,
        "name": entry["name"],
        "plain": entry["plain"],
        "domain": entry["domain"],
        "mode": "published_text",
    }


TEXTBOOK_LIMITATION = (
    "Standard textbook formulas from an explicit allowlist; educational, not advice."
)


def execute(name, args, tool_version):
    if name == "list_equations":
        records = [
            _equation_row(identifier)
            for identifier, entry in EQUATIONS.items()
            if args.topic is None or entry["domain"] == args.topic
        ]
        data, pagination = _page(name, args, records, tool_version)
        result = _envelope(
            "published_text",
            f"explicit textbook allowlist of {len(EQUATIONS)} equations",
            [("CaskeyCoding equation registry (owner-authored)", REGISTRY_SOURCE)],
            [TEXTBOOK_LIMITATION],
            "Standard textbook formulas have no observation date",
        )
    elif name == "get_equation":
        entry = EQUATIONS.get(args.equation_id)
        if entry is None:
            raise InvalidEducationRequest()
        data = {
            **_equation_row(args.equation_id),
            "latex": entry["latex"],
            "variables": [
                {"symbol": s, "meaning": m, "unit": u} for s, m, u in entry["variables"]
            ],
            "assumptions": list(entry["assumptions"]),
            "reference": entry["reference"],
            "worked_example": dict(entry["worked_example"]),
            "related_tool": entry["related_tool"],
        }
        pagination = {"next_cursor": None, "truncated": False, "count": 1}
        sources = [
            ("CaskeyCoding equation registry (owner-authored)", REGISTRY_SOURCE),
        ]
        if args.equation_id == "shannon-entropy":
            sources.append(
                ("CaskeyCoding interactive Entropy Explorer", ENTROPY_EXPLORER_URL)
            )
        sources.append(("Textbook reference", entry["reference"]))
        result = _envelope(
            "published_text",
            f"explicit textbook allowlist of {len(EQUATIONS)} equations",
            sources,
            [TEXTBOOK_LIMITATION],
            "Standard textbook formulas have no observation date",
        )
    elif name == "calculate_option_greeks":
        values = {
            key: _finite(value)
            for key, value in black_scholes(**args.model_dump()).items()
        }
        data = {
            "inputs": args.model_dump(),
            "model": "black-scholes-merton",
            "equation_id": "black-scholes",
            "price": values["price"],
            "d1": values["d1"],
            "d2": values["d2"],
            "delta": values["delta"],
            "gamma": values["gamma"],
            "vega_per_unit_vol": values["vega"],
            "vega_per_vol_point": values["vega"] / 100.0,
            "theta_per_year": values["theta"],
            "theta_per_calendar_day": values["theta"] / 365.0,
            "rho_per_unit_rate": values["rho"],
            "rho_per_percent_point": values["rho"] / 100.0,
            "conventions": [
                "price is in the currency units of spot and strike.",
                "delta: change in option value per 1.00 change in spot.",
                "gamma: change in delta per 1.00 change in spot.",
                "vega_per_unit_vol: change per 1.00 (100 percentage points) of volatility; vega_per_vol_point is per 1 percentage point.",
                "theta: change in value per year of passing time (negative means decay); theta_per_calendar_day divides by 365.",
                "rho_per_unit_rate: change per 1.00 of rate; rho_per_percent_point is per 1 percentage point.",
            ],
            "assumptions": [
                "European exercise; no early exercise premium.",
                "Lognormal prices with constant volatility, rate and continuous dividend yield.",
                "Frictionless market: no transaction costs, taxes or borrowing limits.",
            ],
            "mode": "modeled",
        }
        pagination = {"next_cursor": None, "truncated": False, "count": 1}
        result = _envelope(
            "modeled",
            "computed on request from caller inputs; no dataset",
            [
                ("CaskeyCoding equation registry (owner-authored)", REGISTRY_SOURCE),
                ("Textbook reference", HULL),
            ],
            [
                "Textbook model output from your inputs; not a market quote, forecast or advice.",
            ],
            "Computed on request from caller inputs; no observation date",
        )
    elif name == "simulate_drawdowns":
        drawdowns, terminal = simulate(
            args.annual_drift,
            args.annual_volatility,
            args.horizon_days,
            args.paths,
            args.seed,
        )
        count = len(drawdowns)
        data = {
            "inputs": args.model_dump(),
            "method": "gbm",
            "equation_id": "gbm-monte-carlo",
            "steps_per_year": STEPS_PER_YEAR,
            "label": "simulation, not a forecast",
            "max_drawdown": {
                "mean": _round(sum(drawdowns) / count),
                "p05": _round(quantile(drawdowns, 0.05)),
                "p25": _round(quantile(drawdowns, 0.25)),
                "p50": _round(quantile(drawdowns, 0.5)),
                "p75": _round(quantile(drawdowns, 0.75)),
                "p95": _round(quantile(drawdowns, 0.95)),
                "worst": _round(drawdowns[-1]),
            },
            "probability_max_drawdown": {
                "at_least_10pct": _round(sum(d >= 0.1 for d in drawdowns) / count),
                "at_least_20pct": _round(sum(d >= 0.2 for d in drawdowns) / count),
                "at_least_30pct": _round(sum(d >= 0.3 for d in drawdowns) / count),
                "at_least_50pct": _round(sum(d >= 0.5 for d in drawdowns) / count),
            },
            "terminal_return": {
                "p05": _round(quantile(terminal, 0.05)),
                "p50": _round(quantile(terminal, 0.5)),
                "p95": _round(quantile(terminal, 0.95)),
            },
            "conventions": [
                "Drawdowns and returns are fractions: 0.25 means 25 percent.",
                "Max drawdown is the largest peak-to-trough decline along a path, measured from the running peak including the start.",
                "Percentiles use linear interpolation between closest ranks; values are rounded to 6 decimals.",
                "Each step is one trading day; 252 steps per year.",
            ],
            "assumptions": [
                "Geometric Brownian motion: independent normal log returns with constant drift and volatility.",
                "No fat tails, jumps, volatility clustering, fees or rebalancing; real drawdowns are usually deeper.",
                "Sampling error shrinks with more paths; compare seeds to see it.",
            ],
            "mode": "simulated",
        }
        pagination = {"next_cursor": None, "truncated": False, "count": 1}
        result = _envelope(
            "simulated",
            f"{count} seeded simulated paths from caller assumptions; no dataset",
            [
                ("CaskeyCoding equation registry (owner-authored)", REGISTRY_SOURCE),
                ("Textbook reference", GLASSERMAN),
            ],
            [
                "Simulation, not a forecast. Output depends only on your inputs and seed."
            ],
            "Simulated on request from caller assumptions; no observation date",
        )
    elif name == "calculate_implied_volatility":
        solved = implied_volatility(**args.model_dump())
        data = {
            "equation_id": "implied-vol-rootfind",
            "model": "black-scholes-merton",
            "inputs": args.model_dump(),
            "implied_volatility": solved["implied_volatility"],
            "model_price": solved["model_price"],
            "pricing_error": solved["pricing_error"],
            "iterations": solved["iterations"],
            "converged": solved["converged"],
            "vega_per_vol_point": _finite(solved["vega"] / 100.0),
            "conventions": [
                "implied_volatility is an annualized decimal (0.20 means 20 percent).",
                "pricing_error is model_price minus market_price in the currency units of spot and strike.",
                "vega_per_vol_point is the Black-Scholes-Merton vega at implied_volatility per 1 percentage point (0.01) of volatility.",
                f"Bracketed bisection runs up to {IV_MAX_ITERATIONS} iterations to a pricing tolerance of {IV_TOLERANCE:g}.",
            ],
            "assumptions": [
                "European exercise under the Black-Scholes-Merton model with constant rate and continuous dividend yield.",
                "Option value is strictly increasing in volatility inside the bracket, giving a unique root.",
                "Observed market_price lies strictly between theoretical no-arbitrage bounds and within [BS(vol_low), BS(vol_high)].",
            ],
            "mode": "modeled",
        }
        pagination = {"next_cursor": None, "truncated": False, "count": 1}
        result = _envelope(
            "modeled",
            "computed on request from caller inputs; no dataset",
            [
                ("CaskeyCoding equation registry (owner-authored)", REGISTRY_SOURCE),
                ("Textbook reference", HULL),
            ],
            [
                "Textbook Black-Scholes-Merton inversion from your inputs; not a market quote, forecast or advice.",
            ],
            "Computed on request from caller inputs; no observation date",
        )
    elif name == "calculate_bootstrap_ci":
        stats = bootstrap_ci(
            args.values,
            args.statistic,
            args.confidence_level,
            args.resamples,
            args.seed,
        )
        data = {
            "equation_id": "bootstrap-ci",
            "sample_size": len(args.values),
            "statistic": args.statistic,
            "confidence_level": args.confidence_level,
            "resamples": args.resamples,
            "seed": args.seed,
            "point_estimate": _round(stats["point_estimate"]),
            "ci_low": _round(stats["ci_low"]),
            "ci_high": _round(stats["ci_high"]),
            "bootstrap_mean": _round(stats["bootstrap_mean"]),
            "bootstrap_se": _round(stats["bootstrap_se"]),
            "label": "resampled estimate, not a population guarantee",
            "conventions": [
                "Two-sided percentile interval uses alpha/2 and 1 - alpha/2 quantiles (Hyndman-Fan type 7 linear interpolation) of the sorted resampled statistics.",
                "bootstrap_se is the sample standard deviation (ddof=1) of the bootstrap replicates.",
                "Outputs are rounded to 6 decimals; same inputs and seed always return the same output.",
            ],
            "assumptions": [
                "Observations are independent and identically distributed (use a block bootstrap for serially dependent series).",
                "The observed sample is representative of the underlying distribution; small samples can undercover.",
                "Percentile intervals do not adjust for bias or skewness (unlike BCa intervals).",
            ],
            "mode": "modeled",
        }
        pagination = {"next_cursor": None, "truncated": False, "count": 1}
        result = _envelope(
            "modeled",
            f"{args.resamples} seeded nonparametric bootstrap resamples from {len(args.values)} caller values; no dataset",
            [
                ("CaskeyCoding equation registry (owner-authored)", REGISTRY_SOURCE),
                ("Textbook reference", EFRON_TIBSHIRANI),
            ],
            [
                "Resampled estimate, not a population guarantee. Output depends only on your inputs and seed."
            ],
            "Resampled on request from caller inputs; no observation date",
        )
    elif name == "calculate_shannon_entropy":
        if args.weights is not None:
            input_mode = "weights"
            weights = [float(w) for w in args.weights]
        else:
            input_mode, weights = _tokenize_entropy_text(args.text, args.tokenization)
        metrics = shannon_entropy(
            weights,
            unit=args.unit,
            reference_weights=args.reference_weights,
            outcome_index=args.outcome_index,
        )
        data = {
            "input_mode": input_mode,
            "unit": args.unit,
            "equation_id": "shannon-entropy",
            **metrics,
            "conventions": [
                "Entropy, max_entropy, surprisal, cross-entropy and KL divergence are reported in bits (log base 2) or nats (natural log).",
                "Weights are normalized to probabilities p_i = w_i / sum(w); terms with p_i = 0 contribute 0.",
                "perplexity is 2^H in bits or exp(H) in nats (effective number of equiprobable buckets).",
                "In text mode, char tokenization counts exact Unicode characters and word tokenization splits on whitespace; raw text is never echoed.",
                f"Interactive browser explorer: {ENTROPY_EXPLORER_URL}.",
            ],
            "assumptions": [
                "Discrete finite distribution over the provided buckets or observed tokens.",
                "Normalized entropy H / log(N) is defined only for N >= 2 buckets; when N = 1 it is null with a reason.",
                "Cross-entropy and KL divergence D_KL(P || Q) require reference Q to assign positive weight wherever P has positive weight.",
            ],
            "mode": "modeled",
        }
        pagination = {"next_cursor": None, "truncated": False, "count": 1}
        result = _envelope(
            "modeled",
            "computed on request from caller inputs; no dataset",
            [
                ("CaskeyCoding equation registry (owner-authored)", REGISTRY_SOURCE),
                ("CaskeyCoding interactive Entropy Explorer", ENTROPY_EXPLORER_URL),
                ("Textbook reference", COVER_THOMAS),
            ],
            [
                "Textbook information-theory calculation from your inputs; educational, not advice."
            ],
            "Computed on request from caller inputs; no observation date",
        )
    else:
        raise InvalidEducationRequest()
    result["tool_version"] = tool_version
    result["pagination"] = pagination
    result["data"] = data
    return result
