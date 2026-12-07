"""Conservative product identity, observed prices, watchlists and basket planning."""
from dataclasses import dataclass, asdict
from datetime import datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation
from itertools import combinations
import hashlib
import re
import statistics
import unicodedata


def now():
    return datetime.now(timezone.utc)


def timestamp(value):
    try:
        d = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return d if d.tzinfo else None
    except (ValueError, TypeError):
        return None


def norm(value):
    return ' '.join(re.findall(r'[a-z0-9]+', unicodedata.normalize('NFKC', str(value)).casefold()))


def digest(*values):
    return hashlib.sha256('\x1f'.join(map(str, values)).encode()).hexdigest()[:24]


def money(value):
    try:
        d = Decimal(str(value).replace(',', '').strip())
        if not d.is_finite() or not 0 <= d <= 1000000:
            return None
        return int((d * 100).quantize(Decimal('1')))
    except (InvalidOperation, ValueError, TypeError):
        return None


def rupees(paise):
    return '₹' + (f'{paise / 100:,.2f}'.rstrip('0').rstrip('.') if paise % 100 else f'{paise // 100:,}')


PACK = re.compile(r'(?<!\w)(\d+(?:\.\d+)?)\s*(kg|gms?|grams?|gm|g|litres?|liters?|ml|ltr|l|pcs?|pieces?|count)(?!\w)', re.I)
MULTIPACK = re.compile(r'\b(?:pack\s*of\s*\d+|\d+\s*[x×]\s*\d+|\d+\s*packs?)\b', re.I)


def product_key(name):
    """Exact normalized name and size, not fuzzy substitution. Multipacks remain distinct."""
    text = unicodedata.normalize('NFKC', str(name)).casefold().strip()
    matches = list(PACK.finditer(text))
    if len(matches) != 1 or MULTIPACK.search(text):
        return norm(text)  # conservative: do not conflate complex variants
    m = matches[0]
    q, unit = Decimal(m.group(1)), m.group(2).lower()
    if not 0<q<=1_000_000: return norm(text)
    if unit == 'kg': q, unit = q * 1000, 'g'
    elif unit in ('l', 'ltr', 'litre', 'litres', 'liter', 'liters'): q, unit = q * 1000, 'ml'
    elif unit in ('gm', 'gms', 'gram', 'grams'): unit = 'g'
    elif unit in ('pc', 'pcs', 'piece', 'pieces', 'count'): unit = 'pc'
    return f'{norm(text[:m.start()] + " " + text[m.end():])} {q.normalize():f}{unit}'.strip()


@dataclass(frozen=True)
class Quote:
    product: str
    retailer: str
    price: int  # integer paise
    location: str
    observed: str
    source: str
    evidence: str  # retailer / manual / reported
    in_stock: bool | None = None
    link: str = ''
    reference: int | None = None
    conditions: str = ''
    sku: str = ''

    @property
    def key(self): return product_key(self.product)

    @property
    def id(self):
        return digest(self.key, norm(self.retailer), self.location, self.source, self.sku, self.price, self.observed, self.conditions)

    def record(self): return asdict(self)


def record_quote(market, q):
    """Keep latest price separately and sample history only on change/new day."""
    quotes = market.setdefault('quotes', {})
    latest = market.setdefault('latest', {})
    slot = digest(q.key, norm(q.retailer), q.location, q.evidence, q.sku)
    previous = latest.get(slot)
    if previous and timestamp(previous['observed']) >= timestamp(q.observed):
        if q.id in quotes or timestamp(previous['observed']) == timestamp(q.observed): return False
        quotes[q.id] = q.record()  # out-of-order historical import
        prune_market(market)
        return True
    latest[slot] = q.record()
    fields = ('price','in_stock','reference','conditions')
    if not previous or previous['observed'][:10] != q.observed[:10] or any(previous.get(k)!=getattr(q,k) for k in fields):
        quotes[q.id] = q.record()
    prune_market(market)
    return True


def prune_market(market):
    current = now()
    for section,days,limit in (('quotes',90,3000),('latest',30,500)):
        records=market.setdefault(section,{})
        cutoff=current-timedelta(days=days)
        for k,v in list(records.items()):
            d=timestamp(v.get('observed'))
            if d is None or d<cutoff: records.pop(k,None)
        for k in sorted(records,key=lambda k:records[k]['observed'])[:-limit]: records.pop(k,None)


def quote_rows(market, product, location=None, hours=None, *, comparable=False):
    key = product_key(product)
    cutoff = now() - timedelta(hours=hours) if hours is not None else None
    rows = []
    combined = {**market.get('quotes', {}), **{Quote(**v).id:v for v in market.get('latest',{}).values()}}
    for v in combined.values():
        q = Quote(**v)
        dt = timestamp(q.observed)
        if q.key != key or dt is None or dt>now()+timedelta(minutes=1) or (cutoff and dt < cutoff): continue
        if location and q.location != location: continue
        if comparable and (q.in_stock is not True or q.evidence not in ('retailer', 'manual') or q.conditions): continue
        rows.append(q)
    return sorted(rows, key=lambda q: timestamp(q.observed), reverse=True)


def latest_quotes(market, product, location, hours=2, *, comparable=True, evidence=None):
    # Select latest observation per retailer BEFORE checking stock/conditions, so
    # an older in-stock quote never masks a newer out-of-stock quote.
    latest = {}
    for q in quote_rows(market, product, location, hours):
        if evidence is not None and q.evidence not in evidence: continue
        if comparable and q.evidence not in ('retailer','manual'): continue
        latest.setdefault(norm(q.retailer), q)
    rows = list(latest.values())
    if comparable:
        rows = [q for q in rows if q.in_stock is True and q.evidence in ('retailer', 'manual') and not q.conditions]
    return sorted(rows, key=lambda q: q.price)


def history(market, product, location, retailer=None):
    rows = [q for q in quote_rows(market, product, location, 30*24) if q.evidence in ('retailer','manual') and q.in_stock is True and not q.conditions and (not retailer or norm(q.retailer)==norm(retailer))]
    if not rows: return None
    # Daily medians avoid overweighting a retailer polled more often.
    groups = {}
    for q in rows: groups.setdefault((q.observed[:10], norm(q.retailer)), []).append(q.price)
    prices = [int(statistics.median(v)) for v in groups.values()]
    return {'lowest':min(q.price for q in rows), 'median':int(statistics.median(prices)), 'days':len({k[0] for k in groups}), 'observations':len(rows)}


def watch_hits(market, prefs, location, hours=2):
    for key, w in prefs.get('watch', {}).items():
        rows = latest_quotes(market,w['product'],location,hours,comparable=False)
        for q in rows:
            if q.price <= w['target'] and q.in_stock is not False and not q.conditions:
                yield key, w, q


def optimize_basket(market, items, location, fees, max_stores=2, hours=2):
    """Exact search across store subsets. Fees are explicit estimates in paise.
    No checkout, membership, minimum order, or coupons are inferred."""
    if not items or len(items)>25 or not 1 <= max_stores <= 3:
        raise ValueError('Basket requires 1–25 items and 1–3 stores.')
    matrix = {}
    for product, count in items.items():
        if not 1 <= count <= 99: raise ValueError('Invalid quantity.')
        matrix[product] = {norm(q.retailer): q for q in latest_quotes(market,product,location,hours)}
    stores = sorted(set().union(*(set(v) for v in matrix.values())) & set(fees))
    stores = [s for s in stores if isinstance(fees[s], int) and fees[s] >= 0][:12]
    missing = [p for p, rows in matrix.items() if not set(rows)&set(stores)]
    if missing: return {'missing':missing,'plan':None}
    best = None
    for size in range(1,min(max_stores,len(stores))+1):
        for subset in combinations(stores,size):
            plan = []
            for product, count in items.items():
                candidates = [matrix[product][s] for s in subset if s in matrix[product]]
                if not candidates: break
                q = min(candidates,key=lambda q:(q.price,norm(q.retailer)))
                plan.append((q,count))
            if len(plan)!=len(items): continue
            used = {norm(q.retailer) for q,_ in plan}
            subtotal = sum(q.price*n for q,n in plan)
            fee = sum(fees[s] for s in used)
            candidate = {'plan':plan,'subtotal':subtotal,'fees':fee,'total':subtotal+fee,'stores':len(used),'missing':[]}
            if best is None or (candidate['total'],candidate['stores']) < (best['total'],best['stores']): best=candidate
    return best or {'plan':None,'missing':[]}
