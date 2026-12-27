# ADR-0006: The meaning match needs the same telling words, so it needs no vector index

**Status:** accepted · 2026-12-27 · revises the lookup in [ADR-0003](0003-vectors-in-redis-not-pgvector.md)

## Context

The plan was a nearest-neighbour search over each team's cached questions, with a similarity threshold of 0.95 and a guard on numbers and IDs. Before building it, the real model (`multilingual-e5-small`) scored about 180 question pairs in English, Hindi and Hinglish:

| Pair | Similarity |
|---|---|
| "Move the meeting from Monday to Friday" / "… from Friday to Monday" | 0.9996 |
| "Is Tomato Gold worth it before Diwali?" / "… after Diwali?" | 0.990 |
| "Is the pizza vegetarian?" / "Is the chicken pizza vegetarian?" | 0.973 |
| "How do I contact customer support?" / "How can I reach customer support?" (same question) | 0.964 |
| "What is the capital of France?" / "Tell me the capital of France" (same question) | 0.937 |

Look-alikes score higher than true rewordings, so **no threshold separates them**. On 30 look-alikes the rules had never seen, similarity ≥ 0.95 alone would have served 20 wrong answers. The planned guard on numbers, IDs and negations catches 2 of those 20.

## Decision

Two questions may share an answer only when both hold:

1. **Same telling words, in the same order** (`question_words.py`). Only a short list may differ: articles, "is/are/do", greetings and "please/now" at the ends, "how do I / how can I / how to", "tell me / what is", singular and plural, and a few synonyms. Every other word, number, symbol and negation counts, in any language, so an unknown word makes a miss, not a wrong answer.
2. **Similarity of the full wording ≥ the route's threshold** (default 0.92). The words left out can still change the question, and the embedding judges those.

The telling words are part of the entry's key (`cache:m:{team}:<sha256>`), with the team, route, models, settings and earlier turns. So there is at most one candidate, read in the same `MGET` as the exact entry, and no vector index is needed.

## Consequences

- **0 of 133 look-alikes** are served, against 31 of 50 rewordings. On the pairs kept aside until the rules were final: 0 of 30, against 11 of 20.
- **Pairs that differ only in "the", "an", "of" or "now"** count as the same question on purpose, so they are not in that count: "Is this the end?" / "Is this an end?".
- **The cost is hit rate.** A rewording that uses other key words ("delete my account" / "remove my account") asks the provider again. That costs one provider call; a wrong answer to a customer is worse.
- An ordinary miss never waits for the model: the question is embedded only when a candidate exists, and once more in the background when an answer is stored.
- No index to create, rebuild after a restart or keep in memory; the cache needs plain Redis only.
- A new filler word or synonym is a one-line change, but it must keep `tests/data/question_pairs.json` green.
