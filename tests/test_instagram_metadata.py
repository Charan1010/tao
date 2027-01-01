import hashlib
import json
import unittest
from types import SimpleNamespace

from backend.agents.instagram_metadata import MetadataError, generate_metadata

SCRIPT = json.dumps(
    {
        "title": "Choosing the good",
        "segments": [
            {
                "id": "s1",
                "narration": "Choose what is good rather than what merely feels pleasant.",
                "evidence_ids": ["e1"],
            },
            {
                "id": "s2",
                "narration": "Pause before deciding what will matter tomorrow.",
                "evidence_ids": [],
            },
        ],
    }
).encode()
EVIDENCE = [
    {
        "evidence_id": "e1",
        "verification_status": "verified_locus_only",
        "work": "Katha Upanishad",
        "locus": "1.2.1",
        "source_url": "https://example.test",
    }
]
RESULT = {
    "title": "Pleasant now or better tomorrow?",
    "caption": "Take a pause before choosing. What will matter tomorrow?",
    "hashtags": ["#KathaUpanishad", "#Discernment", "#MindfulChoices", "#mindfulchoices"],
    "grounding": [
        {
            "field": "title",
            "segment_id": "s1",
            "source_excerpt": "Choose what is good",
            "evidence_ids": ["e1"],
        },
        {
            "field": "caption",
            "segment_id": "s2",
            "source_excerpt": "Pause before deciding",
            "evidence_ids": [],
        },
    ],
}


class Fake:
    def __init__(self, result):
        self.result, self.calls = result, []

    async def complete(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        return SimpleNamespace(content=json.dumps(self.result))


class Tests(unittest.IsolatedAsyncioTestCase):
    async def gen(self, result=RESULT, **overrides):
        args = dict(
            topic="Discernment",
            approved_script=SCRIPT,
            approved_script_sha256=hashlib.sha256(SCRIPT).hexdigest(),
            verified_evidence=EVIDENCE,
            video_sha256="a" * 64,
        )
        args.update(overrides)
        return await generate_metadata(Fake(result), **args)

    async def test_success(self):
        m = await self.gen()
        self.assertEqual(len(m.hashtags), 3)
        self.assertEqual(m.script_sha256, hashlib.sha256(SCRIPT).hexdigest())
        self.assertEqual(m.video_sha256, "a" * 64)
        self.assertTrue(m.is_ai_generated)
        self.assertTrue(m.needs_semantic_review)
        self.assertTrue(m.full_caption.startswith(m.title + "\n\n"))

    async def test_stale_script(self):
        with self.assertRaisesRegex(MetadataError, "digest"):
            await self.gen(approved_script=SCRIPT + b" ")

    async def test_bad_hashtags(self):
        with self.assertRaises(MetadataError):
            await self.gen(dict(RESULT, hashtags=["#viral", "#topic", "#topic2"]))

    async def test_invented_quote(self):
        with self.assertRaises(MetadataError):
            await self.gen(dict(RESULT, caption='The scripture says "Do this".'))

    async def test_unverified_evidence(self):
        with self.assertRaises(MetadataError):
            await self.gen(verified_evidence=[dict(EVIDENCE[0], verification_status="unknown")])

    async def test_fabricated_grounding(self):
        bad = dict(
            RESULT,
            grounding=[
                dict(RESULT["grounding"][0], source_excerpt="fake phrase"),
                RESULT["grounding"][1],
            ],
        )
        with self.assertRaises(MetadataError):
            await self.gen(bad)

    async def test_missing_grounding(self):
        with self.assertRaises(MetadataError):
            await self.gen(dict(RESULT, grounding=RESULT["grounding"][:1]))

    async def test_distinct_generation(self):
        other = dict(RESULT, title="What matters after the moment passes?")
        self.assertNotEqual((await self.gen()).title, (await self.gen(other)).title)
