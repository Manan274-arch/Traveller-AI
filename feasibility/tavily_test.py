from dataclasses import dataclass
from pathlib import Path
from time import perf_counter, sleep
from urllib.parse import urlsplit, urlunsplit

from dotenv import dotenv_values
from requests.exceptions import ConnectionError, HTTPError, JSONDecodeError, RequestException, SSLError
from tavily import TavilyClient
from tavily.errors import BadRequestError, ForbiddenError, InvalidAPIKeyError
from tavily.errors import TimeoutError as TavilyTimeoutError
from tavily.errors import UsageLimitExceededError


MAX_RESULTS = 5
BASIC_SEARCH_CREDITS = 1
QUERIES = (
    ("Jaipur accommodation", "Budget hotels or guesthouses in Jaipur under INR 3,000 per night"),
    ("Kyoto attractions", "Kyoto tourist attractions and estimated adult admission fees in JPY"),
    ("Delhi to Agra transportation", "Ways to travel from Delhi to Agra by train, bus, or car"),
)


@dataclass
class SearchResult:
    name: str
    status: str = "FAIL"
    attempts: int = 0
    latency: float = 0.0
    retrieved: int = 0
    valid: int = 0
    duplicates: int = 0
    reported_credits: int = 0
    estimated_credits: int = 0
    unknown_credit_calls: int = 0
    authenticated: bool = False
    stop_remaining: bool = False
    detail: str = ""


def normalized_url(value: object) -> str | None:
    """Check HTTP(S) URL format and ignore fragments when comparing URLs."""
    if not isinstance(value, str) or any(
        character.isspace() or ord(character) < 32 or character == "\\"
        for character in value
    ):
        return None
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError:
        return None
    if url.scheme not in {"http", "https"} or not url.hostname or url.username is not None:
        return None
    host = url.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    if port is not None and (url.scheme, port) not in {("http", 80), ("https", 443)}:
        host = f"{host}:{port}"
    return urlunsplit((url.scheme, host, url.path or "/", url.query, ""))


def inspect_response(
    response: dict, result: SearchResult, seen_urls: set[str], api_key: str
) -> None:
    usage = response.get("usage")
    credits = usage.get("credits") if isinstance(usage, dict) else None
    if type(credits) is int and credits >= 0:
        result.reported_credits = credits
        print(f"Usage metadata: {credits} credits reported by Tavily")
    else:
        result.estimated_credits = BASIC_SEARCH_CREDITS
        print(f"Usage metadata unavailable. Estimated {BASIC_SEARCH_CREDITS} basic-search credit.")

    entries = response.get("results")
    if not isinstance(entries, list) or not entries:
        result.detail = "Tavily returned an empty or malformed results list."
        return

    result.retrieved = len(entries)
    for number, entry in enumerate(entries[:MAX_RESULTS], start=1):
        if not isinstance(entry, dict):
            print(f"  {number}. Malformed result entry")
            continue
        title = entry.get("title")
        url = entry.get("url")
        content = entry.get("content")
        score = entry.get("score")
        url_key = normalized_url(url)
        has_title = isinstance(title, str) and bool(title.strip())
        has_content = isinstance(content, str) and bool(content.strip())
        if url_key is not None:
            if url_key in seen_urls:
                result.duplicates += 1
                print(f"  Result {number} repeats a URL seen earlier in this run.")
            seen_urls.add(url_key)
        if has_title and has_content and url_key is not None:
            result.valid += 1

        display_title = title.strip().replace(api_key, "[REDACTED]") if has_title else "[missing]"
        display_url = url.replace(api_key, "[REDACTED]") if url_key is not None else "[missing or invalid]"
        display_content = content.strip().replace(api_key, "[REDACTED]") if has_content else "[missing]"
        print(f"  {number}. {display_title}")
        print(f"     Source URL: {display_url}")
        print(f"     Extracted content: {display_content}")
        print(f"     Tavily relevance score: {score if type(score) in (int, float) else 'unavailable'}")

    if result.retrieved > MAX_RESULTS:
        result.detail = "Tavily returned more results than requested."
    elif result.valid != result.retrieved:
        result.detail = "One or more results lacked a title, valid HTTP(S) URL, or non-empty content."
    else:
        result.status = "PASS"


def run_search(
    client: TavilyClient, name: str, query: str, seen_urls: set[str], api_key: str
) -> SearchResult:
    result = SearchResult(name)
    print(f"\n{name}\nQuery: {query}")
    for attempt in range(1, 3):
        started = perf_counter()
        result.attempts += 1
        retryable = False
        try:
            response = client.search(
                query,
                search_depth="basic",
                max_results=MAX_RESULTS,
                auto_parameters=False,
                include_answer=False,
                include_raw_content=False,
                include_images=False,
                include_favicon=False,
                include_usage=True,
                timeout=20,
            )
        except InvalidAPIKeyError:
            result.detail = "Authentication failed (HTTP 401). Check TAVILY_API_KEY."
            result.stop_remaining = True
        except UsageLimitExceededError:
            # The SDK does not expose Retry-After on this exception.
            result.detail = "Rate limit reached (HTTP 429). Run again after the limit resets."
            result.stop_remaining = True
        except ForbiddenError:
            result.detail = "Access denied or account credit quota exhausted (HTTP 403, 432, or 433)."
            result.stop_remaining = True
        except BadRequestError:
            result.detail = "Tavily rejected the search parameters (HTTP 400)."
        except (JSONDecodeError, AttributeError):
            result.detail = "Tavily returned a malformed search response."
        except (TavilyTimeoutError, ConnectionError) as error:
            result.detail = f"Network error ({type(error).__name__})."
            retryable = not isinstance(error, SSLError)
        except HTTPError as error:
            status = error.response.status_code if error.response is not None else None
            result.detail = f"Tavily returned HTTP {status}." if status else "HTTP request failed."
            retryable = status in {500, 502, 503, 504}
        except RequestException as error:
            result.detail = f"Request failed ({type(error).__name__})."
        else:
            result.authenticated = True
            result.detail = ""
            result.latency += perf_counter() - started
            inspect_response(response, result, seen_urls, api_key)
            return result

        result.latency += perf_counter() - started
        result.unknown_credit_calls += 1
        if retryable and attempt == 1:
            print(f"  {result.detail} Retrying once in 2 seconds.")
            sleep(2)
        else:
            return result

    return result


def print_report(results: list[SearchResult], setup_error: str) -> None:
    print("\nTavily feasibility report")
    print("Latency is time spent in the SDK, summed across attempts.")
    if setup_error:
        print(f"SKIPPED | Authentication | {setup_error}")
    elif any(result.authenticated for result in results):
        print("PASS | Authentication | Accepted by an authenticated search (no extra call).")
    elif any(result.detail.startswith("Authentication failed") for result in results):
        print("FAIL | Authentication | Tavily rejected the key.")
    else:
        print("SKIPPED | Authentication | Searches did not establish authentication.")

    for result in results:
        latency = f"{result.latency:.2f}s" if result.attempts else "n/a"
        print(
            f"{result.status} | {result.name} | {result.retrieved} retrieved, "
            f"{result.valid} valid, {result.duplicates} repeated URLs | {latency} | "
            f"{result.attempts} API calls | {result.reported_credits} reported credits, "
            f"{result.estimated_credits} estimated, {result.unknown_credit_calls} calls with unknown usage"
        )
        if result.detail:
            print(f"  {result.detail}")

    print(f"Total API calls attempted: {sum(result.attempts for result in results)}")
    print(
        f"Total credits: {sum(result.reported_credits for result in results)} reported + "
        f"{sum(result.estimated_credits for result in results)} estimated. "
        f"Calls with unknown usage: {sum(result.unknown_credit_calls for result in results)}."
    )
    if all(result.status == "PASS" for result in results):
        print("Technical conclusion: authenticated basic search returned usable results for all three queries.")
    else:
        print("Technical conclusion: Tavily technical feasibility remains incomplete.")
    print("Manual review: assess source relevance, publisher credibility, and date of the information.")
    print("Results are retrieved snippets and source URLs. Prices, availability, and booking links are unverified.")
    print("Account credit deduction, retention rights, and public deployment terms require separate verification.")


def main() -> int:
    env_path = Path(__file__).resolve().parents[1] / ".env"
    api_key = (dotenv_values(env_path).get("TAVILY_API_KEY") or "").strip()
    setup_error = "" if api_key else "TAVILY_API_KEY is missing or empty in the root .env."
    results: list[SearchResult] = []
    if setup_error:
        results = [SearchResult(name, status="SKIPPED", detail=setup_error) for name, _ in QUERIES]
    else:
        seen_urls: set[str] = set()
        skip_reason = ""
        with TavilyClient(api_key=api_key) as client:
            for name, query in QUERIES:
                if skip_reason:
                    results.append(SearchResult(name, status="SKIPPED", detail=skip_reason))
                    continue
                result = run_search(client, name, query, seen_urls, api_key)
                results.append(result)
                if result.stop_remaining:
                    skip_reason = result.detail

    print_report(results, setup_error)
    return 0 if all(result.status == "PASS" for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
