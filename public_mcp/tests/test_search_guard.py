import asyncio
import unittest

from public_mcp.content import Corpus
from public_mcp.server import PublicServer


QUESTIONS = [
    (
        "agent fleet model routing",
        (
            "fable-thinks-opus-builds-kimi-types",
            "hello-again-opus",
            "what-a-month-of-ai-coding-agents-costs",
        ),
    ),
    (
        "how many AI coding agents can I run at once",
        ("how-many-ai-coding-agents-at-once",),
    ),
    (
        "what does a month of AI coding agents cost",
        ("what-a-month-of-ai-coding-agents-costs",),
    ),
    (
        "local-first CI pre-push hook",
        ("local-first-ci-pre-push-hook-is-the-gate",),
    ),
    (
        "make an LLM say I don't know",
        ("how-to-make-an-llm-say-i-dont-know",),
    ),
    ("prompt caching prefix match", ("prompt-caching-four-layers",)),
    (
        "Newey-West standard errors backtest",
        ("newey-west-standard-errors-backtest",),
    ),
    (
        "graded Pokemon cards versus the stock market",
        ("the-binder-and-the-benchmark",),
    ),
    ("Ollama on an Orange Pi", ("orange-pi-ollama-homelab",)),
    (
        "multi-region workflow orchestration platform",
        ("case-study-workflow-orchestration",),
    ),
    (
        "shared folder product work cross references",
        ("spec-driven-folder-structure-shared-and-per-product-folders",),
    ),  # "One shared folder and six folders of product work" in the description.
    (
        "Perplexity paid API calls spend guard",
        ("perplexity-integration",),
    ),  # "one function for every paid call, a spend guard" in the description.
    (
        "runbook answers pinned to a source commit",
        ("runbook-librarian-on-an-orange-pi",),
    ),  # "answers runbook questions with the passage and a link pinned to its source commit" in the description.
    (
        "SQLite memory across coding agent sessions",
        ("memory-across-agent-sessions",),
    ),  # "the local SQLite memory store I built" in the description.
    (
        "New York City Marathon Team for Kids family",
        ("the-marathon-i-wanted-my-kids-to-see",),
    ),  # "I finished the New York City Marathon for Team for Kids" in the description.
    (
        "compiler vectorization exp log pricing loop",
        ("how-do-you-know-the-compiler-vectorized-your-loop",),
    ),  # "the one with exp and log in it, stayed scalar" in the description.
    (
        "option Greeks gamma ridge theta slope",
        ("how-to-read-a-3d-option-greeks-surface",),
    ),  # "Gamma is a ridge near the strike" in the description.
    (
        "30-year 1-month yield curve inversion threshold",
        ("how-to-tell-when-the-yield-curve-has-inverted",),
    ),  # "the 30-year yield is more than 0.1 percentage points below the 1-month yield" in the description.
    (
        "decision record rejected alternatives reconsider",
        ("lesson-2-decision-records",),
    ),  # "which alternatives you rejected, and when to reconsider" in the description.
    (
        "5/10 moving average crossover losing periods",
        ("autopsy-five-ten",),
    ),  # "losing periods in three inferred implementations" in the description.
    (
        "order block retest 30 large-cap names",
        ("tested-order-block",),
    ),  # "an order-block retest rule across 30 large-cap names" in the description.
    (
        "Task Scheduler memory pipeline junk sessions",
        ("the-pipeline-that-ate-itself",),
    ),  # "21,264 junk sessions, 38 GB of exhaust" in the description.
    (
        "choose script hook skill or agent",
        ("leverage-by-subtraction",),
    ),  # "a script, a hook, a skill, or an agent" in the description.
    (
        "replay synthetic market crash deterministic scoring",
        ("black-swan-on-a-tuesday",),
    ),  # "replay a synthetic market crash through its scoring code" in the description.
    (
        "Next.js CloudFront Python Lambda DynamoDB S3 CDK",
        ("architecting-caskeycoding-com",),
    ),  # "Next.js on CloudFront, Python Lambdas behind API Gateway" in the description.
    (
        "curated context slice instead of documentation dump",
        ("context-architecture-beats-documentation-dumps",),
    ),  # "each task loads a curated slice, not everything you have" in the description.
    (
        "batch validation accumulator structured errors",
        ("tell-me-everything-thats-wrong",),
    ),  # "the accumulator, phasing, and structured errors" in the description.
    (
        "forecast weekly AI provider limit linear estimate",
        ("case-study-provider-limit-forecast",),
    ),  # "fits a labelled linear estimate of when the limit runs out" in the description.
    (
        "MFA self-service QR enrollment mobile app",
        ("case-study-mfa-at-scale",),
    ),  # "the QR enrollment portal, and co-designed the mobile app" in the description.
    (
        "3 million monitors 2750 application stages",
        ("case-study-fleet-monitoring",),
    ),  # "3 million monitors under standardized management across 2,750+ application stages" in the description.
]


def _guard_failures(corpus, ranker):
    failures = []
    for question, acceptable_ids in QUESTIONS:
        ranked = ranker(question)
        ranks = {
            identifier: ranked.index(identifier) + 1 if identifier in ranked else None
            for identifier in acceptable_ids
        }
        if not ranked or not any(
            rank is not None and rank <= 10 for rank in ranks.values()
        ):
            failure = {
                "question": question,
                "result_count": len(ranked),
                "ranks": ranks,
            }
            failures.append(failure)
            printable_ranks = ", ".join(
                f"{identifier}: {rank if rank is not None else 'not ranked'}"
                for identifier, rank in ranks.items()
            )
            print(f"{question}: {printable_ranks}")
    return failures


def _legacy_substring_ranker(corpus, query):
    folded = query.casefold()
    return [
        item.id
        for item in corpus.items.values()
        if folded
        in " ".join(
            [
                item.title,
                item.description,
                *[section.text for section in item.sections],
            ]
        ).casefold()
    ]


class SearchGuardTests(unittest.TestCase):
    def test_question_set_shape(self):
        corpus = Corpus.load()
        self.assertEqual(len(QUESTIONS), 30)
        self.assertGreaterEqual(len({ids[0] for _, ids in QUESTIONS}), 24)
        for question, acceptable_ids in QUESTIONS:
            self.assertLessEqual(len(question), 160)
            self.assertTrue(acceptable_ids)
            for identifier in acceptable_ids:
                self.assertIn(identifier, corpus.items)

    def test_guard(self):
        corpus = Corpus.load()
        self.assertEqual(_guard_failures(corpus, corpus.rank), [])

    def test_guard_catches_substring_regression(self):
        corpus = Corpus.load()
        failures = _guard_failures(
            corpus, lambda query: _legacy_substring_ranker(corpus, query)
        )
        zero_result_questions = {
            failure["question"] for failure in failures if failure["result_count"] == 0
        }
        self.assertIn("agent fleet model routing", zero_result_questions)

    def test_server_search_answers_with_link(self):
        result = asyncio.run(
            PublicServer(Corpus.load()).call_tool(
                "search_public_content",
                {"query": "Newey-West standard errors backtest"},
            )
        )
        self.assertFalse(result.is_error)
        output = result.structured_content
        self.assertIn(output["status"], ("ok", "stale"))
        self.assertEqual(output["data"][0]["id"], "newey-west-standard-errors-backtest")
        self.assertTrue(
            output["data"][0]["url"].startswith("https://caskeycoding.com/blog/")
        )


if __name__ == "__main__":
    unittest.main()
