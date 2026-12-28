# Optional verified Sanskrit spoken recitation

## Run after merge

Use the usual **M5 audio integration (manual, paid)** workflow. No new Azure
resource, API key or subscription: the separate native Hindi Standard voice
uses the same Speech API, resource and region as the English narrator.

- input_mode: m4_artifact, m4_run_id: 51860709263 for the current pilot episodes
- episode_selection: all (or the already supported episode UUID/revision)
- speech_model: dragon_omni
- voice: en-US-Andrew:DragonHDOmniLatestNeural
- director_mode: llm; llm_provider: azure; performance_detail: sentence
- recitation_voice: hi-IN-MadhurNeural (off preserves the existing narration)
- recitation_delivery: measured (recommended after first audition); solemn remains the default, deeper/natural alternatives
- allow_paid_calls: YES only when the owner chooses to run

The additional male voice applies **only** to spoken original Sanskrit verses.
Microsoft lists Hindi as supported, not Sanskrit. This uses Hindi pronunciation
as a proxy for exact Devanagari input; no translation, music, chanting melody,
claimed Sanskrit expertise or guaranteed bass timbre. Verify the actual
pronunciation and priest-like spoken cadence by listening to the resulting
audio. Other registered male native Hindi Standard candidates: Aarav,
Arjun, Kunal, Rehaan. All require the same real service availability.
No separate paid audition or speech retry is added.

## Delivery controls

| Profile | Relative pitch | Relative speaking rate | Pause at existing half-verse danda |
|---|---:|---:|---:|
| natural | 0 st | 0% | punctuation only |
| solemn | -3 st | -15% | 250 ms |
| measured | 0 st | -15% | 250 ms |
| deeper | -4 st | -20% | 350 ms |

The measured profile retains the accepted solemn pacing and half-verse pause, but removes the pitch reduction following the owner’s live audition. Other profiles are unchanged. Standard Neural supports pitch, rate and break SSML. Use native text and
preserve its exact punctuation and whitespace. Break only after an existing
single danda followed by another verse line; no arbitrary sandhi or word
splitting, no extra terminal break. No unsupported expressive styles or
imitated melodic cadence. These are requested tendencies, not guaranteed
acoustic results; actual speech duration is measured. See [voice catalog](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/language-support?tabs=tts),
[prosody controls](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/speech-synthesis-markup-voice#adjust-prosody),
[SSML break](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/speech-synthesis-markup-structure#add-a-break).

## Source and timing contract

Validated M3 quote_reveal + M4 Sanskrit-displaying overlay must uniquely match
M2's curated verified_quote evidence by ID, receipt, locus, original text and
translation. For each approved occurrence, use exact canonical spoken_quote
unit/segment identity to place the recitation before the English translation.
A preceding same-verse prelude is preferred, including an actual zero-hold
prelude. A combined shot uses its true performance-span boundary; a quote-only
shot begins with recitation. A display-only verified original uses its card
after the approved speech. No invented pronunciation spellings or dialogue.
No verse means no extra synthesis.

Keep all existing English words, narrator, direction, supporting context and
normal pauses. Replace only the actual approved extra reading hold on the
prelude/reading card; a zero-hold verse adds measured duration. Never stretch
or compress a verse to the desired 8 seconds. The final WAV is concatenated
PCM; English word events are offset to the new real sample clock, while
recitations have their own explicit intervals and metadata. Do not infer
English captions during a Sanskrit clip. An exact aggregate English SSML file
is still saved; each new spoken verse also has an isolated recitation-NN.ssml
and recitation-NN.wav cut from the same assembled PCM, with SHA-256 provenance.
A failed requested synthesis aborts rather than silently substituting or
degrading to a different voice.

M6 must use the fresh M5 run and generate/review fresh images for the new
measured timeline (no old-audio resume). M7 verifies source metadata and PCM
digest, and uses the actual recitation window instead of silence detection,
displays **LISTEN TO THE VERSE** during its interval, then retains English
captions. Legacy off mode retains measured-silence behavior and Classic
Neural remains unchanged (recitation opt-in currently requires Omni narrator).
The current M7 portrait duration limit is 180 seconds. If the longer real
recitations put an episode above 180 seconds, M7 fails explicitly; do not
truncate an approved verse or time-stretch to squeeze it in. Use a shorter
approved story in a subsequent run.

Offline validation: exact existing Gita/Katha evidence includes Gita 2.47 and
Katha 1.2.1/1.2.2, the latter with zero hold. Fake speech tests vary real mock
PCM lengths, validate hashes, ensure no English words during recitation,
exercise zero-hold, combined and no-prelude cases, retain normal pauses and
reject altered sources. Mock measured end-to-end M5→M6→M7 using exact source
artifacts passed both episodes with 10-second mock clips; 15-second mock clips
also verified the over-limit Katha rejection. These tests are not an audition,
not generated live speech and not publication-ready.
