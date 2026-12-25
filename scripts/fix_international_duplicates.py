"""Patch only duplicate verification, preserving unrelated production changes."""
import argparse
import ast
from datetime import datetime, timezone
from pathlib import Path

HELPERS = '''

# Full phone verification: the suffix cache and Bitrix return candidates only.
def _canonical_duplicate_phone(value):
    raw = str(value or "").strip()
    digits = "".join(c for c in raw if c in "0123456789")
    international = raw.startswith("+") or raw.startswith("00")
    if raw.startswith("00"):
        digits = digits[2:]
    if not international:
        if len(digits) == 11 and digits.startswith("8"):
            digits = "7" + digits[1:]
        elif len(digits) == 10:
            digits = "7" + digits
    return digits if 7 <= len(digits) <= 15 else ""


def _lead_has_duplicate_phone(lead, phones):
    wanted = {_canonical_duplicate_phone(p) for p in phones}
    wanted.discard("")
    return any(_canonical_duplicate_phone((p or {}).get("VALUE")) in wanted
               for p in (lead.get("PHONE") or []))
'''


def patch_source(source):
    if '# Full phone verification:' in source:
        return source
    origin = '        leads = await self.get_leads_by_ids(list(candidates))\n'
    active = '        active = await self.get_active_lead_ids(list(candidates))\n'
    if source.count(origin) != 1 or source.count(active) != 1:
        raise ValueError('Код отличается от ожидаемого. Файл не изменён.')
    source = source.replace(origin, origin + '        leads = [item for item in leads if _lead_has_duplicate_phone(item, phones)]\n')
    source = source.replace(active, '        verified = await self.get_leads_by_ids(list(candidates))\n        verified_ids = [str(item["ID"]) for item in verified if _lead_has_duplicate_phone(item, phones)]\n        active = await self.get_active_lead_ids(verified_ids)\n')
    source += HELPERS
    ast.parse(source)
    return source


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('file', type=Path)
    args = parser.parse_args()
    original = args.file.read_text()
    updated = patch_source(original)
    if original == updated:
        print('Исправление уже установлено.')
        return
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')
    backup = args.file.with_name(args.file.name + '.before-phone-fix-' + stamp)
    backup.write_text(original)
    temporary = args.file.with_name(args.file.name + '.phone-fix.tmp')
    temporary.write_text(updated)
    temporary.replace(args.file)
    print(f'Исправлено: {args.file}\nРезервная копия: {backup}')


if __name__ == '__main__':
    main()
