"""Text-only location evidence. No retailer stock or delivery verification."""
from dataclasses import dataclass
import re

LOCAL_AREAS = (
    'navi mumbai', 'new mumbai', 'vashi', 'nerul', 'seawoods', 'cbd belapur',
    'belapur', 'sanpada', 'juinagar', 'airoli', 'ghansoli', 'kopar khairane',
    'kopar khairane east', 'koparkhairane', 'kopar khairne', 'turbhe', 'mahape',
    'kharghar', 'kamothe', 'kalamboli', 'panvel', 'new panvel', 'taloja',
    'ulwe', 'roadpali', 'dronagiri', 'khandeshwar', 'mansarovar', 'dighe',
)
LOCAL_PINS = frozenset('400614 400701 400703 400705 400706 400708 400709 400710 410206 410208 410209 410210 410218'.split())
OTHER_AREAS = (
    'delhi ncr', 'delhi-ncr', 'new delhi', 'delhi', 'noida', 'greater noida',
    'gurgaon', 'gurugram', 'faridabad', 'ghaziabad', 'bengaluru', 'bangalore',
    'hyderabad', 'secunderabad', 'pune', 'pimpri chinchwad', 'chennai',
    'kolkata', 'howrah', 'ahmedabad', 'surat', 'vadodara', 'rajkot', 'jaipur',
    'jodhpur', 'lucknow', 'kanpur', 'agra', 'indore', 'bhopal', 'nagpur',
    'nashik', 'nasik', 'aurangabad', 'chhatrapati sambhajinagar', 'solapur',
    'bhubaneswar', 'cuttack', 'patna', 'ranchi', 'jamshedpur', 'guwahati',
    'chandigarh', 'mohali', 'ludhiana', 'amritsar', 'dehradun', 'kochi',
    'cochin', 'thiruvananthapuram', 'trivandrum', 'coimbatore', 'madurai',
    'mysuru', 'mysore', 'mangaluru', 'mangalore', 'visakhapatnam', 'vizag',
    'vijayawada', 'raipur', 'jabalpur', 'meerut', 'varanasi', 'goa',
    'thane', 'dombivli', 'kalyan', 'bhiwandi', 'vasai', 'virar', 'mira road',
    'bandra', 'andheri', 'borivali', 'dadar', 'powai', 'colaba', 'worli',
    'malad', 'goregaon', 'juhu', 'santacruz', 'kurla', 'chembur', 'mulund',
    'south mumbai', 'mumbai city', 'mumbai suburbs',
)


def _words(values):
    return r'(?<!\w)(?:' + '|'.join(re.escape(x) for x in sorted(set(values), key=len, reverse=True)) + r')(?!\w)'


PLACE = re.compile(_words((*LOCAL_AREAS, *OTHER_AREAS, 'mumbai', 'bombay', 'maharashtra')))
LOCAL_PATTERN = _words(LOCAL_AREAS)
NEGATED_LOCAL = re.compile(r"\b(?:not\s+(?:(?:available|valid|working)\s*)?|unavailable|excluding|except|does\s+not\s+work)\s*(?:(?:in|at|for|on)\s+)?" + LOCAL_PATTERN)
LOCATION_PHRASE = re.compile(r"\b(?:in|at|near|for|across)\s+" + PLACE.pattern)
NATIONAL = re.compile(r'\b(?:pan[\s-]*india|all india|across india|nationwide|all cities|all locations|throughout india)\b')
CONTEXT = re.compile(r'\b(?:availab\w*|avail\b|checked|working|works|valid|only|exclusive\w*|location\w*|cit(?:y|ies)|outlet\w*|pincode\w*|pin\s*code\w*|delivery|live\s+in|deal\s+in)\b')
# Require location context for six-digit numbers, not prices, coupons, or URLs.
PIN_CONTEXT = re.compile(r'\b(?:pin(?:\s*codes?)?|pincodes?|postal\s*codes?)\b|\b(?:available|checked|working|valid|only)\s*(?:only\s+)?(?:at|in|for|on|@|:|-)\s*')
PIN_NUMBER = re.compile(r'(?<![\w\d])([1-9]\d{5})(?![\w\d])')
MONEY_OR_CODE = re.compile(r'(?:₹|\brs\.?\s*|\binr\s*|\b(?:coupon|promo|voucher|product|item|sku|otp)\s*(?:code\s*)?[:=-]?\s*)\s*\d[\d,]*', re.I)
CHECK = re.compile(r'\b(?:check|try|verify)\s+(?:in\s+|at\s+|for\s+)?(?:your|yours|other|nearby|local|all\b)\b.*$', re.I)


@dataclass(frozen=True)
class LocationDecision:
    status: str
    label: str
    reason: str
    rank: int

    @property
    def allowed(self):
        return self.status != 'blocked'


def assess_location(text: str, preferred_pincodes=None, *, strict=True, allow_unknown=True) -> LocationDecision:
    """Reject named nonlocal availability by default; unknowns are clearly labeled.

    City/PIN evidence is only a report in a third-party post, never live verification.
    A configurable PIN list represents the region, not the user's exact address.
    """
    pins = LOCAL_PINS if preferred_pincodes is None else frozenset(map(str, preferred_pincodes))
    clean = re.sub(r'https?://\S+', ' ', text.casefold())
    lines = [re.sub(r'[^\S\n]+', ' ', line).strip() for line in clean.splitlines()]
    local, outside, metro, reported_pins = set(), set(), set(), set()
    explicit_local_exclusion = False
    explicit_outside_only = False
    national = False
    for line in lines:
        if not line:
            continue
        # Separate check-your-location instructions from the reported evidence.
        evidence = CHECK.sub('', line)
        places = [m.group() for m in PLACE.finditer(evidence)]
        has_context = bool(CONTEXT.search(evidence) or LOCATION_PHRASE.search(evidence))
        # Local-only standalone location lines and city-headed posts also count.
        local_here = {p for p in places if p in LOCAL_AREAS}
        metro_here = {p for p in places if p in ('mumbai', 'bombay', 'maharashtra')}
        outside_here = {p for p in places if p in OTHER_AREAS}
        standalone = bool(places) and not re.sub(r'[\s,|:/@()&*\-–—]+|\band\b', '', PLACE.sub('', evidence))
        city_heading = bool(PLACE.match(evidence.lstrip('📍* -'))) and bool(re.match(_words((*LOCAL_AREAS,*OTHER_AREAS,'mumbai','bombay','maharashtra'))+r'\s*[:|\-–]', evidence.lstrip('📍* -')))
        if has_context or standalone or city_heading or local_here:
            local.update(local_here)
            metro.update(metro_here)
            if has_context or standalone or city_heading:
                outside.update(outside_here)
        if NEGATED_LOCAL.search(evidence):
            explicit_local_exclusion = True
        if outside_here and not (local_here or metro_here) and re.search(r'\b(?:only|exclusively|exclusive)\b', evidence):
            explicit_outside_only = True
        if NATIONAL.search(evidence) and not re.search(r'\b(?:not|except|excluding)\b', evidence):
            national = True
        no_money = MONEY_OR_CODE.sub(' ', evidence)
        if PIN_CONTEXT.search(no_money) or (has_context and places):
            reported_pins.update(PIN_NUMBER.findall(no_money))
    # Telegram HTML can split the PIN label and its value across text nodes.
    # Accept the next line only if the previous line ends in a location label.
    for previous, following in zip(lines, lines[1:]):
        if PIN_CONTEXT.search(previous) and re.search(r'[:@=\-]\s*$|\b(?:pin|pincode|pin code|available at|available in)\s*$', previous):
            if re.fullmatch(r'[1-9]\d{5}(?:\s*[,/&]\s*[1-9]\d{5})*', following):
                reported_pins.update(PIN_NUMBER.findall(following))
    matching = reported_pins & pins
    blocked = lambda reason: LocationDecision('blocked', '', reason, 0)
    if explicit_local_exclusion:
        return blocked('Navi Mumbai explicitly excluded')
    if explicit_outside_only and not matching:
        return blocked('explicitly restricted outside Navi Mumbai')
    if reported_pins and not matching:
        return blocked('reported PIN outside configured Navi Mumbai area') if strict else LocationDecision('unknown', 'Other PIN reported; check your location', 'nonlocal PIN', 1)
    if matching:
        return LocationDecision('local', 'Navi Mumbai-area PIN reported; check your delivery PIN', 'local PIN: '+', '.join(sorted(matching)), 4)
    if local:
        return LocationDecision('local', 'Navi Mumbai area mentioned: '+', '.join(sorted(local)).title()+'; verify availability', 'local area mentioned', 4)
    if national:
        return LocationDecision('nationwide', 'Nationwide offer reported; verify eligibility', 'nationwide wording', 3)
    if metro and not allow_unknown:
        return blocked('broader Mumbai region only; Navi Mumbai unconfirmed')
    if metro:
        return LocationDecision('metro', 'Mumbai region mentioned; Navi Mumbai not confirmed', 'broader region', 2)
    if outside and strict:
        return blocked('availability reported outside Navi Mumbai: '+', '.join(sorted(outside)))
    if not allow_unknown:
        return blocked('no qualifying local or nationwide evidence')
    return LocationDecision('unknown', 'Location not confirmed for Navi Mumbai; check your app', 'no local availability evidence', 1)
