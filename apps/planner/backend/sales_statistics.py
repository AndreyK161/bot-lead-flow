"""Personal sales statistics: recorded period results and separately labelled live workload.

Never mixes contract amounts with payments or divides unrelated CRM cohorts.
Every external section is isolated: an unavailable source is absent, not zero.
"""
import asyncio
import logging
import re
from datetime import date, datetime, time, timedelta, timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from apps.bot.backend import store
from apps.bot.backend.bitrix_client import BitrixClient
from apps.bot.backend.config import get_settings
from apps.bot.backend.contracts_report import collect_contracts_report
from .integrations import _datetime, _value

logger = logging.getLogger(__name__)
MOSCOW = ZoneInfo('Europe/Moscow')
SECTION_TIMEOUT = 10


def days(start, end):
    return [(start+timedelta(days=i)).isoformat() for i in range((end-start).days+1)]


def increment(values, name):
    values[name] = values.get(name, 0)+1


def answered(row):
    return str(row.get('call_status') or '').casefold() in {'success', 'answered', 'connected'} or max(0, int(row.get('duration_seconds') or 0)) > 0


class SalesStatistics:
    def __init__(self, client=None):
        self.client = client or BitrixClient()

    async def calls(self, bitrix_id, start, end):
        settings = get_settings()
        extensions = sorted({str(key).strip() for key, value in settings.megafon_bitrix_users.items() if str(value) == str(bitrix_id)})
        zero = {'total': 0, 'outbound': 0, 'answered': 0, 'missed': 0, 'incoming': 0, 'incoming_answered': 0,
                'incoming_missed': 0, 'long_calls': 0, 'duration_seconds': 0, 'average_seconds': 0, 'unique_numbers': 0}
        if not extensions:
            return {'configured': False, **zero, 'daily': {}}
        lower = datetime.combine(start, time.min, MOSCOW)
        upper = datetime.combine(end+timedelta(days=1), time.min, MOSCOW)
        # The broad SQL window also tolerates offset-bearing timestamps in local
        # SQLite. Exact inclusive Moscow-day bounds are enforced below for both DBs.
        rows = await asyncio.to_thread(store.rows,
            'SELECT call_id,started_at,direction,call_status,duration_seconds,client_phone FROM megafon_calls '
            'WHERE manager_extension IN ('+','.join('?' for _ in extensions)+') AND started_at>=? AND started_at<?',
            (*extensions, (lower.astimezone(timezone.utc)-timedelta(days=1)).isoformat(), (upper.astimezone(timezone.utc)+timedelta(days=1)).isoformat()))
        daily = {day: {'total': 0, 'outbound': 0, 'answered': 0} for day in days(start, end)}
        selected, seen = [], set()
        for row in rows:
            at = _datetime(row.get('started_at'))
            if not at or not lower <= at < upper or row['call_id'] in seen:
                continue
            seen.add(row['call_id']); selected.append(row)
            bucket = daily[at.astimezone(MOSCOW).date().isoformat()]
            bucket['total'] += 1
            if str(row.get('direction') or '').casefold() in {'out','outgoing','outbound'}:
                bucket['outbound'] += 1; bucket['answered'] += int(answered(row))
        outgoing = [row for row in selected if str(row.get('direction') or '').casefold() in {'out','outgoing','outbound'}]
        incoming = [row for row in selected if str(row.get('direction') or '').casefold() in {'in','incoming','inbound'}]
        connected = [row for row in outgoing if answered(row)]
        incoming_answered = sum(answered(row) for row in incoming)
        duration = sum(max(0, int(row.get('duration_seconds') or 0)) for row in connected)
        numbers = set()
        for row in outgoing:
            digits = re.sub(r'\D', '', str(row.get('client_phone') or ''))
            if len(digits) == 10: digits = '7'+digits
            elif len(digits) == 11 and digits.startswith('8'): digits = '7'+digits[1:]
            if len(digits) >= 7: numbers.add(digits)
        return {'configured': True, 'total': len(selected), 'outbound': len(outgoing), 'answered': len(connected),
                'missed': len(outgoing)-len(connected), 'incoming': len(incoming), 'incoming_answered': incoming_answered,
                'incoming_missed': len(incoming)-incoming_answered, 'long_calls': sum(max(0,int(row.get('duration_seconds') or 0)) >= 180 for row in connected),
                'duration_seconds': duration, 'average_seconds': round(duration/len(connected)) if connected else 0,
                'unique_numbers': len(numbers), 'daily': daily}

    async def processed(self, bitrix_id, start, end):
        rows = await asyncio.to_thread(store.rows,
            "SELECT entity_id,current_stage_id,current_stage_name,processed_at FROM crm_items "
            "WHERE entity_type='lead' AND processed_by_id=? AND processed_at IS NOT NULL", (str(bitrix_id),))
        labels_live = True
        try:
            statuses = await asyncio.wait_for(self.client.get_lead_statuses(), timeout=2)
        except Exception:
            statuses = []; labels_live = False
        names = {str(item['STATUS_ID']): str(item['NAME']) for item in statuses if item.get('STATUS_ID') and item.get('NAME')}
        stages, daily, seen = {}, {day: 0 for day in days(start,end)}, set()
        for row in rows:
            at = _datetime(row.get('processed_at'))
            if not at or not start <= at.astimezone(MOSCOW).date() <= end or row['entity_id'] in seen:
                continue
            seen.add(row['entity_id'])
            increment(stages, names.get(str(row.get('current_stage_id'))) or str(row.get('current_stage_name') or row.get('current_stage_id') or 'Без стадии'))
            daily[at.astimezone(MOSCOW).date().isoformat()] += 1
        return {'processed': len(seen), 'stages': stages, 'daily': daily, 'stage_labels_live': labels_live}

    async def live_leads(self, bitrix_id):
        rows, statuses = await asyncio.gather(
            self.client._call_all('crm.lead.list', {'filter': {'ASSIGNED_BY_ID': str(bitrix_id), 'STATUS_SEMANTIC_ID': 'P'},
                'select': ['ID','ASSIGNED_BY_ID','STATUS_ID','STATUS_SEMANTIC_ID']}), self.client.get_lead_statuses())
        names = {str(item['STATUS_ID']): str(item['NAME']) for item in statuses}
        stages, seen, unprocessed = {}, set(), 0
        for row in rows:
            id = str(row['ID']); stage = str(row.get('STATUS_ID') or '')
            if id in seen or str(row.get('ASSIGNED_BY_ID')) != str(bitrix_id) or row.get('STATUS_SEMANTIC_ID') != 'P':
                continue
            seen.add(id); name = names.get(stage, stage or 'Без стадии'); increment(stages, name)
            unprocessed += int(stage == 'NEW' or ' '.join(name.split()).casefold() == 'не обработан')
        return {'total': len(seen), 'unprocessed': unprocessed, 'stages': stages}

    async def live_deals(self, bitrix_id):
        category = str(get_settings().track_deal_category_id)
        rows, statuses = await asyncio.gather(self.client.get_user_deals(bitrix_id, category), self.client.get_deal_stages(category))
        names = {str(item['STATUS_ID']): str(item['NAME']) for item in statuses}
        semantics = {str(item['STATUS_ID']): str(item.get('SEMANTICS') or 'P') for item in statuses}
        stages, seen = {}, set()
        for row in rows:
            id = str(row['ID']); stage = str(row.get('STAGE_ID') or '')
            semantic = str(row.get('STAGE_SEMANTIC_ID') or semantics.get(stage,'P'))
            if id in seen or str(row.get('ASSIGNED_BY_ID')) != str(bitrix_id) or str(row.get('CATEGORY_ID')) != category or semantic in {'S','F'} or row.get('CLOSED') == 'Y':
                continue
            seen.add(id); increment(stages,names.get(stage,stage or 'Без стадии'))
        return {'total': len(seen), 'category_id': category, 'stages': stages}

    async def tasks(self, bitrix_id):
        now = datetime.now(MOSCOW)
        end = datetime.combine(now.date()+timedelta(days=1), time.min, MOSCOW)
        parsed = urlsplit(get_settings().bitrix_webhook_url)
        portal = f'{parsed.scheme}://{parsed.netloc}'
        start, seen, due, overdue, urgent = 0, set(), 0, 0, []
        pages = set()
        while True:
            if start in pages: raise ValueError('Repeated CRM task page')
            pages.add(start)
            payload = await self.client._call_payload('tasks.task.list', {'filter': {'RESPONSIBLE_ID': [str(bitrix_id)], '<DEADLINE': end.isoformat(), '!STATUS': [5,7]},
                'order': {'DEADLINE': 'ASC','ID': 'ASC'}, 'select': ['ID','TITLE','DEADLINE','STATUS','RESPONSIBLE_ID'], 'start': start})
            result = payload.get('result') or {}
            rows = (result.get('tasks') or []) if isinstance(result,dict) else result
            for row in rows:
                id = str(_value(row,'id','ID') or '')
                at = _datetime(_value(row,'deadline','DEADLINE'))
                if not id.isdigit() or id in seen or not at or at >= end or str(_value(row,'responsibleId','RESPONSIBLE_ID')) != str(bitrix_id) or str(_value(row,'status','STATUS')) in {'5','7'}:
                    continue
                seen.add(id); due += int(at.astimezone(MOSCOW).date() == now.date()); overdue += int(at < now)
                if at < now:
                    urgent.append({'id': id, 'title': str(_value(row,'title','TITLE') or f'Задача #{id}'), 'deadline': at.isoformat(),
                        'url': f'{portal}/company/personal/user/{bitrix_id}/tasks/task/view/{int(id)}/'})
            if 'next' not in payload: break
            start = int(payload['next'])
        urgent.sort(key=lambda row: (_datetime(row['deadline']),int(row['id'])))
        return {'due_today': due, 'overdue': overdue, 'items': urgent[:10]}

    async def collect(self, bitrix_id: int, start: date, end: date):
        operations = {'calls': self.calls(bitrix_id,start,end), 'leads': self.processed(bitrix_id,start,end),
            'contracts': collect_contracts_report(bitrix_id,start,end), 'live_leads': self.live_leads(bitrix_id),
            'live_deals': self.live_deals(bitrix_id), 'tasks': self.tasks(bitrix_id)}
        async def section(name, operation):
            try:
                return name, await asyncio.wait_for(operation,timeout=SECTION_TIMEOUT), None
            except Exception as error:
                # Exceptions from external APIs may contain credential-bearing URLs.
                logger.warning('Sales statistics source failed section=%s error=%s',name,type(error).__name__)
                return name, None, 'Источник временно недоступен. Повторите обновление.'
        values = await asyncio.gather(*(section(name, operation) for name,operation in operations.items()))
        results = {name: value for name,value,_ in values}
        errors = {name: error for name,_,error in values if error}
        calls, leads = results['calls'], results['leads']
        daily = [{'day': day, 'outbound': calls['daily'].get(day,{}).get('outbound',0) if calls and calls['configured'] else None,
                  'answered': calls['daily'].get(day,{}).get('answered',0) if calls and calls['configured'] else None,
                  'processed': leads['daily'].get(day,0) if leads else None} for day in days(start,end)]
        if calls is not None: calls = {key: value for key,value in calls.items() if key != 'daily'}
        if leads is not None: leads = {key: value for key,value in leads.items() if key != 'daily'}
        return {'available': any(value is not None for value in results.values()), 'period': {'start': start.isoformat(),'end': end.isoformat()},
                'generated_at': datetime.now(timezone.utc).isoformat(), 'timezone': 'Europe/Moscow', 'calls': calls, 'leads': leads,
                'contracts': results['contracts'], 'workload': {'leads': results['live_leads'],'deals': results['live_deals'],'tasks': results['tasks']},
                'daily': daily, 'errors': errors}
