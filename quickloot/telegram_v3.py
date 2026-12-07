"""Telegram multipart upload and authenticated single-chat update polling."""
import json
import time
import requests
from .sources_v3 import safe_link

class Rejected(RuntimeError):
    def __init__(self,code,retry_after=0): self.code=code; self.retry_after=max(0,min(86400,int(retry_after or 0))); super().__init__(f'Telegram rejected ({code})')
class Uncertain(RuntimeError): pass


def clip(text,n):
    # Telegram limits UTF-16 units; retain valid Unicode boundaries.
    return text.encode('utf-16-le')[:n*2].decode('utf-16-le',errors='ignore')


class Telegram:
    def __init__(self,token,chat,session=None,owner=None):
        if not token or not chat: raise ValueError('Telegram secrets missing')
        self.token=token; self.chat=str(chat); self.owner=str(owner or chat); self.client=session or requests.Session()

    def call(self,method,payload,files=None):
        try:
            kwargs={'data':{k:json.dumps(v,ensure_ascii=False) if isinstance(v,(dict,list,bool)) else v for k,v in payload.items()},'files':files} if files else {'json':payload}
            r=self.client.post(f'https://api.telegram.org/bot{self.token}/{method}',timeout=(4,15),allow_redirects=False,**kwargs)
            if r.status_code in (400,401,403,409,429):
                retry=0
                if r.status_code==429:
                    try: retry=r.json().get('parameters',{}).get('retry_after',0)
                    except (ValueError,TypeError,AttributeError): pass
                raise Rejected(r.status_code,retry)
            if r.status_code!=200: raise Uncertain('Telegram response uncertain')
            data=r.json()
            if data.get('ok') is not True:
                code=data.get('error_code')
                if code in (400,401,403,409,429): raise Rejected(code,data.get('parameters',{}).get('retry_after',0))
                raise Uncertain('Telegram response uncertain')
            return data.get('result')
        except (requests.RequestException,ValueError): raise Uncertain('Telegram response uncertain') from None

    def message(self,text,keyboard=None,chat_id=None):
        p={'chat_id':str(chat_id or self.chat),'text':clip(text,4000),'link_preview_options':{'is_disabled':True}}
        if keyboard: p['reply_markup']={'inline_keyboard':keyboard}
        return self.call('sendMessage',p)

    def send(self,text,caption,images,keyboard=None):
        if len(images)>1:
            files={}; media=[]
            for i,(data,mime) in enumerate(images[:5]):
                name='photo'+str(i); ext={'image/jpeg':'jpg','image/png':'png','image/webp':'webp'}[mime]
                files[name]=(name+'.'+ext,data,mime)
                m={'type':'photo','media':'attach://'+name}
                if i==0: m['caption']=clip(caption,1024)
                media.append(m)
            try: return self.call('sendMediaGroup',{'chat_id':self.chat,'media':media},files),'album'
            except Rejected as e:
                if e.code!=400: raise
                print('PHOTO_ALBUM_REJECTED; trying first image')
        if images:
            data,mime=images[0]; ext={'image/jpeg':'jpg','image/png':'png','image/webp':'webp'}[mime]
            p={'chat_id':self.chat,'caption':clip(caption,1024)}
            if keyboard: p['reply_markup']={'inline_keyboard':keyboard}
            try: return self.call('sendPhoto',p,{'photo':('photo.'+ext,data,mime)}),'photo'
            except Rejected as e:
                if e.code!=400: raise
                print('PHOTO_FALLBACK: multipart upload rejected')
        return self.message(text,keyboard),'text'

    def updates(self,offset):
        payload={'timeout':0,'limit':100,'allowed_updates':['message','callback_query']}
        if offset is not None: payload['offset']=offset
        result=self.call('getUpdates',payload)
        if not isinstance(result,list): raise Uncertain('Invalid update list')
        return result

    def answer_callback(self,ident,text):
        return self.call('answerCallbackQuery',{'callback_query_id':ident,'text':clip(text,180)})


def keyboard(deal_id,offer,source):
    row=[]
    if safe_link(offer): row.append({'text':'View offer (unverified)','url':offer})
    if safe_link(source): row.append({'text':'Original source','url':source})
    return ([row] if row else [])+[[{'text':'Save','callback_data':'save:'+deal_id},{'text':'Not relevant','callback_data':'mute:'+deal_id}]]
