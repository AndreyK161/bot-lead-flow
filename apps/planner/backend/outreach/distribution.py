"""Whole-date balancing, ported from the supplied Obzvon exact optimizer.

A bounded runtime rejects expensive requests instead of labelling an approximate
assignment as optimal. No lead is split away from its creation date.
"""
from itertools import permutations
import time
from ..store import DomainError

PERIODS = (3, 4, 5, 6, 7, 10, 15, 16, 17, 18, 19, 20)
STAGES = [{"id": "IN_PROCESS", "name": "Недозвон"}, {"id": "PROCESSED", "name": "Неудобно говорить"}, {"id": "NEW", "name": "Не обработан"}]


def balance(counts, managers, seconds=5):
    rows = sorted([(day, count) for day, count in counts.items() if count > 0], key=lambda row: (-row[1], row[0]))
    size, total = len(managers), sum(row[1] for row in rows)
    if not 1 <= size <= 4 or len(rows) > 20 or any(type(count) is not int or count < 0 for count in counts.values()):
        raise DomainError("Допустимы 1–4 менеджера и не более 20 дат.", 422)
    if not rows:
        return {"variants": [], "total": 0, "has_more": False}
    deadline = time.monotonic()+seconds
    calls = 0
    def tick():
        nonlocal calls
        calls += 1
        if calls % 1024 == 0 and time.monotonic() > deadline:
            raise DomainError("Точный расчёт занял слишком много времени. Уменьшите период или число участников.", 503)
    def score(loads):
        return max(loads)-min(loads), sum(value*value for value in loads)
    def feasible(loads, spread):
        if spread < 0:
            return False
        low = max(0, max(loads)-spread, total/size-spread)
        return sum(max(load, low) for load in loads) <= total+1e-7
    def variance_bound(loads, remaining):
        levels = sorted(loads)
        for i in range(1, size):
            need = (levels[i]-levels[i-1])*i
            if remaining >= need:
                remaining -= need
                levels[:i] = [levels[i]]*i
            else:
                levels[:i] = [value+remaining/i for value in levels[:i]]
                remaining = 0
                break
        if remaining:
            levels = [value+remaining/size for value in levels]
        return sum(value*value for value in levels)
    # Improve the greedy bound before the exact search (same move search as source).
    bins = [[] for _ in range(size)]
    seed = [0]*size
    for index, (_, count) in enumerate(rows):
        target = min(range(size), key=lambda i: seed[i])
        seed[target] += count; bins[target].append(index)
    for _ in range(len(rows)*2):
        improvement = None
        current = score(seed)
        for origin, indexes in enumerate(bins):
            for index in indexes:
                count = rows[index][1]
                for target in range(size):
                    if target == origin:
                        continue
                    seed[origin] -= count; seed[target] += count
                    value = score(seed)
                    seed[target] -= count; seed[origin] += count
                    if value < current and (improvement is None or value < improvement[0]):
                        improvement = (value, index, origin, target)
        if improvement is None:
            break
        _, index, origin, target = improvement
        bins[origin].remove(index); bins[target].append(index)
        seed[origin] -= rows[index][1]; seed[target] += rows[index][1]
    best = score(seed)
    suffix = [0]*(len(rows)+1)
    for i in range(len(rows)-1, -1, -1):
        suffix[i] = suffix[i+1]+rows[i][1]
    seen = set()
    loads = []
    def search(index):
        nonlocal best
        tick()
        full = loads+[0]*(size-len(loads))
        if not feasible(full, best[0]):
            return
        if not feasible(full, best[0]-1) and variance_bound(full, suffix[index]) > best[1]+1e-7:
            return
        key = (index, tuple(sorted(full)))
        if key in seen:
            return
        if len(seen) >= 400000:
            raise DomainError("Расчёт слишком сложен. Уменьшите период или число участников.", 503)
        seen.add(key)
        if index == len(rows):
            best = min(best, score(full))
            return
        count = rows[index][1]
        for group in sorted(range(len(loads)), key=lambda i: loads[i]):
            loads[group] += count; search(index+1); loads[group] -= count
        if len(loads) < size:
            loads.append(count); search(index+1); loads.pop()
    search(0)
    variants, signatures = [], set()
    groups, loads = [], []
    more = False
    def emit():
        nonlocal more
        dates = [tuple(sorted(rows[i][0] for i in group)) for group in groups]+[()]*(size-len(groups))
        for permutation in permutations(range(size)):
            signature = tuple(dates[i] for i in permutation)
            if signature in signatures:
                continue
            signatures.add(signature)
            if len(variants) == 6:
                more = True
                return
            assignments = []
            for manager, index in zip(managers, permutation):
                assignments.append({"employee_id": manager["id"], "bitrix_id": manager["bitrix_id"], "name": manager["name"],
                    "dates": list(dates[index]), "count": sum(counts[day] for day in dates[index])})
            variants.append({"assignments": assignments, "spread": best[0]})
    def collect(index):
        tick()
        if more:
            return
        full = loads+[0]*(size-len(loads))
        if not feasible(full, best[0]) or variance_bound(full, suffix[index]) > best[1]+1e-7:
            return
        if index == len(rows):
            if score(full) == best:
                emit()
            return
        for i in range(len(loads)):
            loads[i] += rows[index][1]; groups[i].append(index)
            collect(index+1)
            groups[i].pop(); loads[i] -= rows[index][1]
            if more:
                return
        if len(loads) < size:
            loads.append(rows[index][1]); groups.append([index]); collect(index+1); groups.pop(); loads.pop()
    collect(0)
    return {"variants": variants, "total": total, "has_more": more, "spread": best[0]}
