"""Check that a Diagnosis actually quotes the sources it cites.

Validation proves a :class:`~investigator.models.Diagnosis` has the right
*shape*. It cannot prove the quotes are real: a model can return four
well-formed fields whose ``quote`` it paraphrased, trimmed or invented
outright. These checks compare every quote back against the source text.
"""

from __future__ import annotations

from investigator.models import Diagnosis

#: Shortest quote that can count as grounding. A handful of characters ("240",
#: "error") is a substring of almost any source, so it proves nothing about
#: whether the model actually read it.
MIN_QUOTE_CHARS = 10


def find_evidence_problems(diagnosis: Diagnosis, sources: dict[str, str]) -> list[str]:
    """Find every citation in ``diagnosis`` that does not hold up.

    Args:
        diagnosis: A validated diagnosis whose evidence is to be checked.
        sources: The source text the model was given, keyed by ``source_id``.

    Returns:
        One message per problem, in evidence order, each naming the offending
        ``source_id`` and ``quote`` so the model can correct it. Empty if every
        quote is an exact substring, of at least :data:`MIN_QUOTE_CHARS`
        characters, of the source it cites.
    """
    problems: list[str] = []

    for position, item in enumerate(diagnosis.evidence, start=1):
        if item.source_id not in sources:
            known = ", ".join(f'"{k}"' for k in sorted(sources)) or "none"
            problems.append(
                f'Evidence {position} cites source_id "{item.source_id}", which is not '
                f"a source you were given. The source_ids you have are: {known}. "
                f'The quote was: "{item.quote}"'
            )
            continue

        stripped = item.quote.strip()
        if len(stripped) < MIN_QUOTE_CHARS:
            problems.append(
                f'Evidence {position} quotes "{item.quote}" from source_id '
                f'"{item.source_id}", which is too short to be evidence. Quote at '
                f"least {MIN_QUOTE_CHARS} characters, copied exactly."
            )
            continue

        if item.quote not in sources[item.source_id]:
            problems.append(
                f'Evidence {position} quotes "{item.quote}" from source_id '
                f'"{item.source_id}", but that text does not appear there. Copy a span '
                f"character for character from the source, or drop the citation."
            )

    return problems
