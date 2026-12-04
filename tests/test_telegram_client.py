import unittest
from html.parser import HTMLParser
from unittest.mock import AsyncMock, patch

from apps.bot.backend.telegram_client import (
    TELEGRAM_TEXT_LIMIT,
    edit_message_text,
    send_telegram_message,
    set_chat_menu_button,
    split_telegram_html,
)


class _StrictHtmlParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.stack = []

    def handle_starttag(self, tag, attrs):
        self.stack.append(tag)

    def handle_endtag(self, tag):
        assert self.stack and self.stack.pop() == tag


class TelegramMessageSplittingTests(unittest.IsolatedAsyncioTestCase):
    def test_short_message_is_not_changed(self):
        self.assertEqual(split_telegram_html("Привет <b>мир</b>"), ["Привет <b>мир</b>"])

    def test_long_html_is_split_into_valid_chunks(self):
        text = "<b>Отчёт</b>\n" + "".join(
            f'<a href="https://example.test/{index}">Лид №{index}</a>, '
            for index in range(500)
        )

        chunks = split_telegram_html(text)

        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(chunk) <= TELEGRAM_TEXT_LIMIT for chunk in chunks))
        for chunk in chunks:
            parser = _StrictHtmlParser()
            parser.feed(chunk)
            self.assertEqual(parser.stack, [])

    def test_long_text_inside_tag_is_closed_and_reopened(self):
        chunks = split_telegram_html("<code>" + "x" * 9000 + "</code>")

        self.assertEqual(len(chunks), 3)
        self.assertTrue(all(chunk.startswith("<code>") and chunk.endswith("</code>") for chunk in chunks))
        self.assertTrue(all(len(chunk) <= TELEGRAM_TEXT_LIMIT for chunk in chunks))

    async def test_send_uses_last_chunk_for_keyboard_and_return_value(self):
        call = AsyncMock(side_effect=[
            {"result": {"message_id": 10}},
            {"result": {"message_id": 11}},
        ])
        keyboard = {"inline_keyboard": [[{"text": "OK", "callback_data": "ok"}]]}
        with patch("apps.bot.backend.telegram_client._call", new=call):
            result = await send_telegram_message("x" * 5000, chat_id=123, reply_markup=keyboard)

        self.assertEqual(result["message_id"], 11)
        self.assertNotIn("reply_markup", call.await_args_list[0].args[1])
        self.assertEqual(call.await_args_list[1].args[1]["reply_markup"], keyboard)

    async def test_long_edit_sends_followups_and_moves_keyboard(self):
        call = AsyncMock(return_value={"result": {"message_id": 11}})
        keyboard = {"inline_keyboard": [[{"text": "OK", "callback_data": "ok"}]]}
        with patch("apps.bot.backend.telegram_client._call", new=call):
            await edit_message_text(123, 10, "x" * 5000, reply_markup=keyboard)

        self.assertEqual(call.await_args_list[0].args[0], "editMessageText")
        self.assertEqual(call.await_args_list[0].args[1]["reply_markup"], {"inline_keyboard": []})
        self.assertEqual(call.await_args_list[1].args[0], "sendMessage")
        self.assertEqual(call.await_args_list[1].args[1]["reply_markup"], keyboard)

    async def test_sets_native_web_app_menu_button_for_requested_chat(self):
        call = AsyncMock(return_value={"ok": True, "result": True})
        with patch("apps.bot.backend.telegram_client._call", new=call):
            await set_chat_menu_button(
                "https://lead.prav-buro.ru/miniapp",
                chat_id=1297686797,
            )

        call.assert_awaited_once_with("setChatMenuButton", {
            "chat_id": 1297686797,
            "menu_button": {
                "type": "web_app",
                "text": "Отчёты",
                "web_app": {"url": "https://lead.prav-buro.ru/miniapp"},
            },
        })



class TelegramRecipientTests(unittest.IsolatedAsyncioTestCase):
    async def test_checks_real_private_chat_without_sending_a_message(self):
        from apps.bot.backend.telegram_client import validate_private_recipient
        call=AsyncMock(return_value={"ok":True,"result":{"id":8579449545,"type":"private","first_name":"Алина"}})
        with patch('apps.bot.backend.telegram_client._call',new=call):
            result=await validate_private_recipient(8579449545)
        self.assertEqual(result['id'],8579449545)
        call.assert_awaited_once_with('getChat',{'chat_id':8579449545})

    async def test_bad_ids_never_reach_telegram(self):
        from apps.bot.backend.telegram_client import validate_private_recipient, TelegramRecipientUnavailable
        with patch('apps.bot.backend.telegram_client._call',new=AsyncMock()) as call:
            for id in (0,-1,True,'123',2**63):
                with self.assertRaises(TelegramRecipientUnavailable):await validate_private_recipient(id)
        call.assert_not_awaited()

    async def test_missing_and_blocked_chats_are_distinguished_from_network_and_token_failures(self):
        import httpx
        from apps.bot.backend.telegram_client import validate_private_recipient, TelegramApiError, TelegramRecipientUnavailable, TelegramRecipientCheckFailed
        for code in (400,403):
            with patch('apps.bot.backend.telegram_client._call',new=AsyncMock(side_effect=TelegramApiError('chat not found',error_code=code))):
                with self.assertRaises(TelegramRecipientUnavailable):await validate_private_recipient(123)
        for error in (TelegramApiError('unauthorized',error_code=401),TelegramApiError('rate limit',error_code=429),httpx.ConnectError('credential-bearing request'),TimeoutError()):
            with patch('apps.bot.backend.telegram_client._call',new=AsyncMock(side_effect=error)):
                with self.assertRaises(TelegramRecipientCheckFailed) as result:await validate_private_recipient(123)
                self.assertNotIn('credential-bearing',str(result.exception))

    async def test_wrong_chat_or_malformed_response_is_rejected(self):
        from apps.bot.backend.telegram_client import validate_private_recipient, TelegramRecipientCheckFailed, TelegramRecipientUnavailable
        for result in ({},{'result':{'id':999,'type':'private'}},{'result':{'id':'123','type':'private'}}):
            with patch('apps.bot.backend.telegram_client._call',new=AsyncMock(return_value=result)):
                with self.assertRaises(TelegramRecipientCheckFailed):await validate_private_recipient(123)
        with patch('apps.bot.backend.telegram_client._call',new=AsyncMock(return_value={'result':{'id':123,'type':'group'}})):
            with self.assertRaises(TelegramRecipientUnavailable):await validate_private_recipient(123)

if __name__ == "__main__":
    unittest.main()
