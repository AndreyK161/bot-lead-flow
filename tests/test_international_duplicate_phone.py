import unittest
from unittest.mock import AsyncMock
from apps.bot.backend.bitrix_client import BitrixClient, _canonical_duplicate_phone
from scripts.fix_international_duplicates import patch_source


class InternationalPhoneTests(unittest.IsolatedAsyncioTestCase):
    def test_normalization_preserves_country(self):
        n = _canonical_duplicate_phone
        self.assertNotEqual(n('+19999999999'), n('+79999999999'))
        self.assertNotEqual(n('+449999999999'), n('+79999999999'))
        self.assertEqual(n('8 (999) 123-45-67'), n('+7 999 123 45 67'))
        self.assertEqual(n('9991234567'), n('+79991234567'))
        self.assertEqual(n('00442012345678'), n('+44 20 1234 5678'))
        self.assertEqual(n(None), '')

    async def test_candidates_require_full_phone_including_legacy_cache(self):
        for candidate_phone, expected in [('+79999999999', None), ('+19999999999', '5'), (None, None)]:
            with self.subTest(candidate_phone=candidate_phone):
                c = BitrixClient(webhook_url='https://example.com/rest/1/test/')
                c.find_duplicate_lead_ids = AsyncMock(return_value=['5'])
                c.get_leads_by_ids = AsyncMock(return_value=[{'ID': '5', 'PHONE': [{'VALUE': candidate_phone}], 'STATUS_ID': 'NEW', 'STATUS_SEMANTIC_ID': 'P'}])
                c.get_lead_statuses = AsyncMock(return_value=[])
                self.assertEqual(await c.find_duplicate_origin_lead(['+19999999999'], exclude_lead_id='99', extra_candidate_ids=['5']), expected)

    def test_patcher_preserves_unrelated_changes_and_is_idempotent(self):
        old = 'async def untouched():\n    return "production edit"\n\nclass Client:\n    async def origin(self):\n        leads = await self.get_leads_by_ids(list(candidates))\n    async def active(self):\n        active = await self.get_active_lead_ids(list(candidates))\n'
        updated = patch_source(old)
        self.assertIn('return "production edit"', updated)
        self.assertEqual(patch_source(updated), updated)
        with self.assertRaises(ValueError):
            patch_source('unexpected version')
