from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter, sleep

from dotenv import dotenv_values
from groq import APIConnectionError, APIStatusError, AuthenticationError, RateLimitError
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.runnables import Runnable
from langchain_core.tools import tool
from langchain_groq import ChatGroq
from pydantic import BaseModel, ConfigDict, Field, ValidationError


PRIMARY_MODEL = "openai/gpt-oss-120b"
COMPARISON_MODEL = "openai/gpt-oss-20b"
TEXT_PROMPT = "Suggest three activities for a first day in Kyoto, in three short bullets."
MAX_OUTPUT_TOKENS = 512
# Allow room for prompts, schemas, tool definitions and message overhead.
TOKENS_PER_ATTEMPT = 1536
REQUESTS_PER_MINUTE, REQUESTS_PER_DAY = 30, 1000
TOKENS_PER_MINUTE, TOKENS_PER_DAY = 8000, 200000
MAX_RETRY_DELAY = 10.0


class DayPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    day: int = Field(ge=1)
    activities: list[str] = Field(min_length=1)
    estimated_cost_jpy: int = Field(ge=0)


class Itinerary(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    destination: str = Field(min_length=1)
    duration_days: int = Field(ge=1)
    days: list[DayPlan] = Field(min_length=1)


class TripCosts(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    accommodation: int = Field(ge=0)
    transportation: int = Field(ge=0)
    food: int = Field(ge=0)
    activities: int = Field(ge=0)


@tool(args_schema=TripCosts)
def calculate_trip_cost(
    accommodation: int, transportation: int, food: int, activities: int
) -> int:
    """Add four estimated trip costs in the same currency."""
    return accommodation + transportation + food + activities


class CheckFailed(Exception):
    """A test failure with a fixed message safe to display."""


class CheckSkipped(Exception):
    """A test that cannot proceed within this run's budget."""


@dataclass
class ApiAttempt:
    test: str
    model: str
    started_at: float
    elapsed: float = 0.0
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    reasoning_tokens: int | None = None
    error: str = ""


@dataclass
class TestResult:
    name: str
    model: str
    status: str
    error: str = ""


def format_usage(attempts: list[ApiAttempt]) -> str:
    parts = []
    for label, field in (
        ("input", "input_tokens"),
        ("output", "output_tokens"),
        ("total", "total_tokens"),
        ("reasoning", "reasoning_tokens"),
    ):
        values = [getattr(attempt, field) for attempt in attempts]
        known = [value for value in values if value is not None]
        amount = str(sum(known)) if known else "n/a"
        if known and len(known) < len(values):
            amount += " (partial)"
        parts.append(f"{label}={amount}")
    return ", ".join(parts)


class GroqRun:
    def __init__(self, api_key: str) -> None:
        self.api_key = api_key
        self.attempts: list[ApiAttempt] = []
        self.rate_limited_models: set[str] = set()
        self.authentication_failed = False

    def invoke(self, test: str, model: str, runnable: Runnable, prompt: object) -> object:
        """Measure every attempt and retry a transient failure at most once."""
        for attempt_number in range(2):
            if self.authentication_failed:
                raise CheckSkipped("The shared Groq API key failed authentication.")
            if model in self.rate_limited_models:
                raise CheckSkipped("This model reached a provider rate limit earlier in the run.")

            now = perf_counter()
            today = [
                attempt for attempt in self.attempts
                if attempt.model == model and now - attempt.started_at < 86400
            ]
            minute = [attempt for attempt in today if now - attempt.started_at < 60]
            for window, request_limit, token_limit in (
                (minute, REQUESTS_PER_MINUTE, TOKENS_PER_MINUTE),
                (today, REQUESTS_PER_DAY, TOKENS_PER_DAY),
            ):
                reserved = sum(
                    max(attempt.total_tokens or 0, TOKENS_PER_ATTEMPT) for attempt in window
                )
                if len(window) >= request_limit or reserved + TOKENS_PER_ATTEMPT > token_limit:
                    raise CheckSkipped("This invocation would exceed the local quota budget.")

            attempt = ApiAttempt(test, model, now)
            self.attempts.append(attempt)
            retry_delay = 2.0
            retryable = False
            rate_limited = False
            try:
                response = runnable.invoke(prompt)
            except AuthenticationError:
                self.authentication_failed = True
                attempt.error = "Authentication failed (HTTP 401)."
            except RateLimitError as error:
                rate_limited = retryable = True
                attempt.error = "Groq rate limit reached (HTTP 429)."
                retry_after = error.response.headers.get("retry-after")
                if retry_after:
                    try:
                        retry_delay = max(retry_delay, float(retry_after))
                    except ValueError:
                        # An unfamiliar retry hint may represent a longer wait.
                        retry_delay = MAX_RETRY_DELAY + 1
            except APIConnectionError as error:
                retryable = True
                attempt.error = f"Network request failed ({type(error).__name__})."
            except APIStatusError as error:
                retryable = error.status_code >= 500
                attempt.error = f"Groq returned HTTP {error.status_code}."
            except Exception as error:
                attempt.error = f"Invocation failed ({type(error).__name__})."
            finally:
                attempt.elapsed = perf_counter() - now

            if not attempt.error:
                message = response["raw"] if isinstance(response, dict) else response
                if isinstance(message, AIMessage):
                    usage = message.usage_metadata or {}
                    provider_usage = message.response_metadata.get("token_usage") or {}
                    attempt.input_tokens = usage.get("input_tokens", provider_usage.get("prompt_tokens"))
                    attempt.output_tokens = usage.get("output_tokens", provider_usage.get("completion_tokens"))
                    attempt.total_tokens = usage.get("total_tokens", provider_usage.get("total_tokens"))
                    details = provider_usage.get("completion_tokens_details") or {}
                    attempt.reasoning_tokens = (usage.get("output_token_details") or {}).get(
                        "reasoning", details.get("reasoning_tokens")
                    )
                return response

            if retryable and attempt_number == 0 and retry_delay <= MAX_RETRY_DELAY:
                sleep(retry_delay)
                continue
            if rate_limited:
                self.rate_limited_models.add(model)
            raise CheckFailed(attempt.error)

        raise AssertionError("Every invocation must return or raise within two attempts.")


def test_basic_text_generation(run: GroqRun, model: ChatGroq, test: str) -> str:
    response = run.invoke(test, model.model_name, model, TEXT_PROMPT)
    if not isinstance(response, AIMessage) or not response.text.strip():
        raise CheckFailed("The text response was empty.")
    text = response.text.strip()
    print(text.replace(run.api_key, "[REDACTED]"))
    return text


def test_structured_output(run: GroqRun, model: ChatGroq, test: str) -> None:
    structured_model = model.with_structured_output(
        Itinerary, method="json_schema", strict=True, include_raw=True
    )
    result = run.invoke(
        test, model.model_name, structured_model,
        "Make a one-day Kyoto itinerary with two short activities and an estimated JPY cost.",
    )
    if result["parsing_error"] is not None or not isinstance(result["parsed"], Itinerary):
        raise CheckFailed("The structured response failed Pydantic validation.")
    itinerary = result["parsed"]
    if [day.day for day in itinerary.days] != list(range(1, itinerary.duration_days + 1)):
        raise CheckFailed("The day plans did not match the itinerary duration.")
    print(itinerary.model_dump_json(indent=2).replace(run.api_key, "[REDACTED]"))


def test_tool_calling(run: GroqRun, model: ChatGroq, test: str) -> None:
    expected_costs = TripCosts(accommodation=120, transportation=35, food=60, activities=25)
    prompt = HumanMessage(
        content="Use the trip cost tool with USD amounts: accommodation 120, "
        "transportation 35, food 60, activities 25. After the tool runs, reply with "
        "its total as a bare integer representing USD, with no other text."
    )
    tool_model = model.bind_tools([calculate_trip_cost])
    response = run.invoke(test, model.model_name, tool_model, [prompt])
    if response.invalid_tool_calls or len(response.tool_calls) != 1:
        raise CheckFailed("Expected exactly one valid trip cost tool call.")
    call = response.tool_calls[0]
    if call["name"] != calculate_trip_cost.name or not call.get("id"):
        raise CheckFailed("The tool call had an unexpected name or missing ID.")
    try:
        costs = TripCosts.model_validate(call["args"])
    except ValidationError:
        raise CheckFailed("The tool arguments failed validation.") from None
    if costs != expected_costs:
        raise CheckFailed("The tool arguments differed from the supplied costs.")

    tool_result = calculate_trip_cost.invoke(costs.model_dump())
    tool_message = ToolMessage(
        content=str(tool_result), tool_call_id=call["id"], name=calculate_trip_cost.name
    )
    final_response = run.invoke(test, model.model_name, model, [prompt, response, tool_message])
    if (
        final_response.tool_calls
        or final_response.invalid_tool_calls
        or final_response.text.strip() != str(tool_result)
    ):
        raise CheckFailed("The final response did not return the exact tool total.")
    print(f"Verified tool total in final response: USD {tool_result}")


def test_model_comparison(run: GroqRun, model: ChatGroq, test: str) -> None:
    # The basic test already used the same prompt and model settings on 120B.
    test_basic_text_generation(run, model, test)


def run_test(
    name: str, model: str, check: Callable[[], object], missing_key: bool
) -> TestResult:
    if missing_key:
        return TestResult(name, model, "SKIPPED", "GROQ_API_KEY is missing from the root .env.")
    print(f"\n{name} ({model})")
    try:
        check()
    except CheckSkipped as error:
        return TestResult(name, model, "SKIPPED", str(error))
    except CheckFailed as error:
        return TestResult(name, model, "FAIL", str(error))
    except Exception as error:
        # Raw SDK and validation errors can contain request data or credentials.
        return TestResult(name, model, "FAIL", f"Unexpected error ({type(error).__name__}).")
    return TestResult(name, model, "PASS")


def print_report(run: GroqRun, results: list[TestResult]) -> None:
    print("\nGroq feasibility report")
    for result in results:
        attempts = [attempt for attempt in run.attempts if attempt.test == result.name]
        elapsed = f"{sum(attempt.elapsed for attempt in attempts):.2f}s" if attempts else "n/a"
        print(f"{result.status} | {result.name} | {result.model} | {elapsed} | {format_usage(attempts)}")
        if result.error:
            print(f"  {result.error}")
        for number, attempt in enumerate(attempts, start=1):
            detail = f" | {attempt.error}" if attempt.error else ""
            print(f"  Attempt {number} | {attempt.elapsed:.2f}s | {format_usage([attempt])}{detail}")

    print("\nModel comparison (same prompt and generation settings)")
    text_results = (results[0], results[-1])
    if all(result.status == "PASS" for result in text_results):
        primary, comparison = (
            next(attempt for attempt in run.attempts if attempt.test == result.name and not attempt.error)
            for result in text_results
        )
        print(f"20B minus 120B successful invocation latency: {comparison.elapsed - primary.elapsed:+.2f}s")
        if comparison.total_tokens is not None and primary.total_tokens is not None:
            print(f"20B minus 120B token consumption: {comparison.total_tokens - primary.total_tokens:+d}")
        print("Manual quality review: compare relevance, practical detail, and clarity in the two replies.")
    else:
        print("Side-by-side comparison unavailable because one or both text tests did not pass.")
    for model in (PRIMARY_MODEL, COMPARISON_MODEL):
        attempts = [attempt for attempt in run.attempts if attempt.model == model]
        print(f"{model}: {len(attempts)} attempted API calls | {format_usage(attempts)}")
    print(f"Total API calls attempted: {len(run.attempts)}")
    print(f"Total reported token consumption: {format_usage(run.attempts)}")
    print("Quota checks cover this run. Provider limits also reflect other account traffic.")
    if all(result.status == "PASS" for result in results):
        print("Technical conclusion: text, structured output, and tool calling passed this run.")
    else:
        print("Technical conclusion: feasibility is incomplete. See the failed or skipped rows.")
    print("Provider terms, public deployment eligibility, and long-term free-tier access are unverified.")


def main() -> int:
    env_path = Path(__file__).resolve().parents[1] / ".env"
    api_key = (dotenv_values(env_path).get("GROQ_API_KEY") or "").strip()
    run = GroqRun(api_key)
    checks = (
        ("Basic text generation", PRIMARY_MODEL, test_basic_text_generation),
        ("Structured output", PRIMARY_MODEL, test_structured_output),
        ("Tool calling", PRIMARY_MODEL, test_tool_calling),
        ("Model comparison (20B text)", COMPARISON_MODEL, test_model_comparison),
    )
    results = []
    for name, model_name, check in checks:
        def run_check() -> object:
            model = ChatGroq(
                model=model_name, api_key=api_key, timeout=30.0, max_retries=0,
                max_tokens=MAX_OUTPUT_TOKENS, reasoning_effort="low", temperature=0,
            )
            return check(run, model, name)

        results.append(run_test(name, model_name, run_check, missing_key=not api_key))

    print_report(run, results)
    return 0 if all(result.status == "PASS" for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
