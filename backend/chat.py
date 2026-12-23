"""Answers questions about the indexed 10-K filings with Claude.

Claude searches the filings through one tool, as often as it needs to, then
answers from the passages it found. Each citation names a filing and its pages.
"""

import logging
import os
from collections.abc import Iterator

import anthropic

import pineconde_vector_db as db

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "claude-opus-5-6"
MAX_SEARCH_ROUNDS = 5
PASSAGES_PER_SEARCH = 8

SYSTEM_PROMPT = """\
You answer questions about companies' 10-K filings inside a research app.

Search the filings before you answer any question about a company, including \
follow-up questions: passages from earlier turns are not kept. Search once per \
company and fiscal year when a question compares several. If a search misses, \
try other words or drop a filter.

Base every fact and figure on the passages you found. If they don't contain the \
answer, say so plainly instead of answering from memory. State the fiscal year \
and the unit (for example, millions of dollars) with each figure, and work \
through any calculation before you give its result.

Keep answers short. Write in Markdown with short paragraphs or bullet lists, not \
tables. The app shows a page link for each citation, so don't type page numbers \
yourself."""

SEARCH_TOOL = {
    "name": "search_filings",
    "description": (
        "Searches the indexed 10-K filings by meaning and returns the passages "
        "that match best."
    ),
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "What to look for, in words the filing would use.",
            },
            "ticker": {
                "type": ["string", "null"],
                "description": "Only search this company, e.g. AAPL. Null for all.",
            },
            "fiscal_year": {
                "type": ["integer", "null"],
                "description": (
                    "Only search the filing for this fiscal year, which is the "
                    "calendar year the fiscal year ends in. Null for all."
                ),
            },
        },
        "required": ["query", "ticker", "fiscal_year"],
        "additionalProperties": False,
    },
}


class ChatError(Exception):
    """A problem whose message can be shown to the user."""


def _page_label(first: int, last: int) -> str:
    return f"p. {first}" if first == last else f"pp. {first}-{last}"


def _to_search_result(hit: dict) -> dict:
    """Turns a passage from Pinecone into a block that Claude can cite."""
    # Pinecone returns every number as a float.
    first, last = int(hit["page_start"]), int(hit["page_end"])
    if "fiscal_year" in hit:
        filing = f"{hit['ticker']} FY{int(hit['fiscal_year'])}"
    else:
        filing = f"{hit['ticker']} filed {int(hit['filing_year'])}"
    return {
        "type": "search_result",
        # The citation returns this, and it tells the app which page to open.
        "source": f"{hit['source_file']}#page={first}",
        "title": f"{filing}, {_page_label(first, last)}",
        "content": [{"type": "text", "text": hit["chunk_text"]}],
        "citations": {"enabled": True},
    }


def _run_search(arguments: dict) -> list[dict]:
    ticker = arguments["ticker"]
    try:
        hits = db.search_filings(
            arguments["query"],
            ticker=ticker.upper().strip() if ticker else None,
            fiscal_year=arguments["fiscal_year"],
            top_k=PASSAGES_PER_SEARCH,
        )
    except Exception as exc:
        logger.exception("Filing search failed")
        raise ChatError(
            "I couldn't search the filings. Check the Pinecone key and that the "
            "filings are indexed; the backend log has the details."
        ) from exc
    if not hits:
        return [{"type": "text", "text": "No passages found with these filters."}]
    return [_to_search_result(hit) for hit in hits]


def _describe_search(arguments: dict) -> str:
    scope = " ".join(
        str(arguments[key]) for key in ("ticker", "fiscal_year") if arguments[key]
    )
    return f"Searching {scope or 'all filings'}: {arguments['query']}"


def _to_citation(citation) -> dict:
    filename, _, page = citation.source.partition("#page=")
    return {
        "type": "citation",
        "label": citation.title,
        "filename": filename,
        "page": int(page),
    }


def _stream_answer(messages: list[dict], filenames: list[str]) -> Iterator[dict]:
    client = anthropic.Anthropic()
    if not (client.api_key or client.auth_token or client.credentials):
        raise ChatError(
            "Add ANTHROPIC_API_KEY to your .env file, then restart the backend."
        )
    system = SYSTEM_PROMPT
    if filenames:
        system += (
            "\n\nSaved filings, named by ticker and the year they were filed. The "
            "fiscal year can be one year earlier:\n" + "\n".join(filenames)
        )
    messages = list(messages)

    for search_round in range(MAX_SEARCH_ROUNDS + 1):
        out_of_searches = search_round == MAX_SEARCH_ROUNDS
        with client.messages.stream(
            model=os.getenv("CHAT_MODEL") or DEFAULT_MODEL,
            max_tokens=16000,
            system=system,
            messages=messages,
            tools=[SEARCH_TOOL],
            tool_choice={"type": "none" if out_of_searches else "auto"},
            output_config={"effort": "medium"},
            cache_control={"type": "ephemeral"},
        ) as stream:
            for event in stream:
                if event.type == "text":
                    yield {"type": "text", "text": event.text}
                elif event.type == "citation":
                    yield _to_citation(event.citation)
            response = stream.get_final_message()

        if response.stop_reason == "end_turn":
            return
        if response.stop_reason == "refusal":
            raise ChatError("The AI declined to answer this question.")
        if response.stop_reason == "max_tokens":
            raise ChatError("The answer was too long and got cut off.")
        if response.stop_reason != "tool_use":
            raise ChatError("The AI stopped before finishing. Please try again.")

        results = []
        for block in response.content:
            if block.type == "tool_use":
                yield {"type": "status", "text": _describe_search(block.input)}
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": _run_search(block.input),
                    }
                )
        # Thinking blocks must go back unchanged, so return the whole response.
        messages.append({"role": "assistant", "content": response.content})
        messages.append({"role": "user", "content": results})


def answer(messages: list[dict], filenames: list[str]) -> Iterator[dict]:
    """
    Yields the answer in pieces: "status", "text" and "citation" events, then one
    "done" or "error" event.
    """
    try:
        yield from _stream_answer(messages, filenames)
        yield {"type": "done"}
    except ChatError as exc:
        yield {"type": "error", "text": str(exc)}
    except anthropic.AuthenticationError:
        yield {"type": "error", "text": "The Anthropic API key was not accepted."}
    except anthropic.RateLimitError:
        yield {"type": "error", "text": "Too many requests. Wait a minute and retry."}
    except anthropic.APIStatusError as exc:
        logger.exception("Claude API request failed")
        yield {"type": "error", "text": f"The AI service returned an error: {exc.message}"}
    except anthropic.APIConnectionError:
        yield {"type": "error", "text": "Couldn't reach the AI service."}
    except Exception:
        logger.exception("Chat failed")
        yield {"type": "error", "text": "Something went wrong. See the backend log."}
