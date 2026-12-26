# Phrase audition implementation notes

The optional workflow input `performance_detail=phrase` preserves the sentence-level
baseline as the default. It divides long sentences at at most one safe punctuation
boundary, never splits a spoken quote, and retains immutable source offsets.
Previously approved M3 pronunciation aliases can be reused for exact terms across
beats and repeated occurrences. The reviewed pronunciation file
`reviewed_pronunciations.json` is deliberately empty until a human has approved IPA
for the selected voice; an entry has `voice`, `term`, `ipa`, and `source` (the
review evidence). IPA is not inferred from Sanskrit IAST or LLM guesses.
