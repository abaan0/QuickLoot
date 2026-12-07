"""Read-only authorized retailer adapters. No cart, checkout or private API scraping."""
import json
import os
from urllib.parse import urlsplit
import requests
from .market import Quote, money, now, timestamp, product_key, norm, PACK


class RetailerError(RuntimeError): pass


def parse_instamart(result, location, observed=None):
    """Map documented search_products structuredContent; never guess variants."""
    if result.get('isError'): raise RetailerError('Instamart rejected search')
    envelope=result.get('structuredContent')
    if not isinstance(envelope,dict) or envelope.get('success') is not True or not isinstance(envelope.get('data'),dict):
        raise RetailerError('Unsupported Instamart result schema')
    products=envelope['data'].get('products')
    if not isinstance(products,list): raise RetailerError('Missing products')
    quotes=[]
    for p in products:
        for v in p.get('variations',[]):
            name=v.get('displayName') or p.get('displayName')
            brand=v.get('brandName') or p.get('brand') or ''
            size=v.get('quantityDescription') or ''
            if not isinstance(name,str) or not isinstance(size,str) or not size or not v.get('skuId') or not isinstance(v.get('price'),dict): continue
            if brand and not name.casefold().startswith(str(brand).casefold()): name=str(brand)+' '+name
            if not norm(name).replace(' ','').endswith(norm(size).replace(' ','')): name+=' '+size
            price=money(v['price'].get('offerPrice'))
            reference=money(v['price'].get('mrp'))
            stock=v.get('isInStockAndAvailable')
            if price is None or type(stock) is not bool: continue
            quotes.append(Quote(name,'Instamart',price,location,observed or now().isoformat(),'instamart:mcp','retailer',stock,reference=reference,sku=str(v['skuId'])))
    return quotes


class Instamart:
    endpoint='https://mcp.swiggy.com/im'
    def __init__(self, token, address_id, location, session=None):
        if not token or not address_id or not location: raise RetailerError('Missing authorized Instamart token/address/location')
        self.client=session or requests.Session()
        self.headers={'Authorization':'Bearer '+token,'Accept':'application/json, text/event-stream','Content-Type':'application/json'}
        self.address_id=address_id; self.location=location; self.counter=0

    def _request(self, method, params=None, notification=False):
        self.counter+=1
        body={'jsonrpc':'2.0','method':method}
        if params is not None: body['params']=params
        if not notification: body['id']=self.counter
        try:
            with self.client.post(self.endpoint,json=body,headers=self.headers,timeout=(4,10),allow_redirects=False,stream=True) as r:
                if r.status_code not in (200,202): raise RetailerError(f'Instamart HTTP {r.status_code}')
                session=r.headers.get('Mcp-Session-Id')
                if session: self.headers['Mcp-Session-Id']=session
                if notification: return {}
                if 'text/event-stream' in r.headers.get('Content-Type',''):
                    # Read the response event for this request only; cap event size.
                    event=[]; size=0
                    for line in r.iter_lines():
                        size+=len(line)
                        if size>2_000_000: raise RetailerError('Oversized MCP response')
                        if line.startswith(b'data:'): event.append(line[5:].strip())
                        elif not line and event:
                            payload=json.loads(b'\n'.join(event)); event=[]
                            if payload.get('id')==self.counter: break
                    else: raise RetailerError('Missing MCP response')
                else:
                    data=bytearray()
                    for chunk in r.iter_content(65536):
                        data.extend(chunk)
                        if len(data)>2_000_000: raise RetailerError('Oversized MCP response')
                    payload=json.loads(data)
                if payload.get('id')!=self.counter or 'error' in payload or not isinstance(payload.get('result'),dict): raise RetailerError('MCP protocol error')
                return payload['result']
        except (requests.RequestException,ValueError,TypeError) as e: raise RetailerError('Instamart connection or schema error') from None

    def __enter__(self):
        result=self._request('initialize',{'protocolVersion':'2025-06-18','capabilities':{},'clientInfo':{'name':'QuickLoot','version':'3.0'}})
        version=result.get('protocolVersion')
        if not isinstance(version,str): raise RetailerError('Missing MCP protocol version')
        self.headers['MCP-Protocol-Version']=version
        self._request('notifications/initialized',notification=True)
        return self

    def __exit__(self,*args): self.client.close()

    def search(self,product):
        result=self._request('tools/call',{'name':'search_products','arguments':{'query':product,'addressId':self.address_id}})
        return [q for q in parse_instamart(result,self.location) if q.key==product_key(product)]


def parse_feed(data, location):
    """A documented normalized feed contract for permitted retailer/provider data."""
    if not isinstance(data,dict) or not isinstance(data.get('quotes'),list): raise RetailerError('Invalid authorized feed schema')
    rows=[]
    for v in data['quotes'][:300]:
        if not isinstance(v,dict): continue
        if not all(isinstance(v.get(k),str) and 0<len(v[k])<=160 for k in ('product','retailer','location','observed','sku')): continue
        dt=timestamp(v['observed']); price=money(v.get('price'))
        if not dt or not -60<=(now()-dt).total_seconds()<=7200 or price is None or v['location']!=location or type(v.get('in_stock')) is not bool: continue
        # An authorized feed is still an observation, not a guarantee of checkout price.
        conditions=v.get('conditions','')
        if not isinstance(conditions,str): continue
        rows.append(Quote(v['product'],v['retailer'],price,location,dt.astimezone(now().tzinfo).isoformat(),'authorized-feed','retailer',v['in_stock'],reference=money(v.get('reference_price')),conditions=conditions[:200],sku=v['sku']))
    return rows


def fetch_feed(url,token,location):
    try:
        p=urlsplit(url)
        if p.scheme!='https' or not p.hostname or p.username or p.password or p.fragment or p.port not in (None,443): raise RetailerError('Invalid feed URL')
        # The URL is an operator-supplied secret, never sourced from an offer or chat.
        with requests.get(url,headers={'Authorization':'Bearer '+token} if token else {},timeout=(4,10),allow_redirects=False,stream=True) as r:
            if r.status_code!=200: raise RetailerError(f'Feed HTTP {r.status_code}')
            data=bytearray()
            for chunk in r.iter_content(65536):
                data.extend(chunk)
                if len(data)>1_000_000: raise RetailerError('Feed too large')
            return parse_feed(json.loads(data),location)
    except (requests.RequestException,ValueError) as e: raise RetailerError('Authorized feed connection/schema error') from None
