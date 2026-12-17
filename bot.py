"""Запуск: python3 bot.py --demo, --check или без параметров для VK."""
import argparse
import getpass
import json
import logging
import os
import queue
import threading
import sys
import time
import urllib.parse
import urllib.request
from http.client import HTTPException
from planner import Planner, ticket

def keyboard(rows):
    colors = {"Добавить":"positive", "Да, удалить":"negative", "Мои задачи":"primary"}
    return json.dumps({"one_time":False, "buttons":[[
        {"action":{"type":"text","label":s},"color":colors.get(s,"secondary")} for s in row]
        for row in rows]},ensure_ascii=False)

def request(url, params, post=False):
    if urllib.parse.urlparse(url).scheme != "https":
        raise OSError("Ожидался HTTPS")
    data = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(url,data) if post else url+"?"+data.decode()
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            obj=json.load(r)
        if not isinstance(obj,dict):
            raise ValueError
        return obj
    except (ValueError,HTTPException, OSError) as e:
        raise OSError(type(e).__name__) from None

class VKError(OSError):
    def __init__(self, method, error):
        self.code = error.get("error_code", "?")
        self.method = method
        msg = str(error.get("error_msg", "")).lower()
        self.disabled = "long" in msg and ("disabled" in msg or "not enabled" in msg)
        super().__init__(f"VK {method}, код {self.code}")


def explain(vk, error):
    if error.code in (5, 27):
        return "VK не принял ключ. Используйте действующий ключ сообщества."
    if error.code != 15 or error.method != "groups.getLongPollServer":
        return str(error)
    if error.disabled:
        return "VK сообщает, что Long Poll выключен. Включите его в разделе «Работа с API»."
    try:
        permissions = vk.api("groups.getTokenPermissions").get("permissions")
        if isinstance(permissions, list):
            names = {item["name"] for item in permissions if item.get("setting")}
            missing = [label for key,label in (("manage","Управление сообществом"),
                       ("messages","Сообщения сообщества")) if key not in names]
            if missing:
                return ("Не хватает прав — " + ", ".join(missing) +
                        ". Создайте ключ с обоими правами (manage и messages).")
            return (f"Оба права есть. Проверьте, что ключ принадлежит группе {vk.group}, "
                    "а в ней включены Long Poll API и сообщения сообщества.")
    except (OSError, AttributeError, KeyError, TypeError):
        pass
    return ("VK отказал в доступе. Проверьте права ключа manage и messages, "
            f"принадлежность ключа группе {vk.group} и включение Long Poll API.")


class VK:
    def __init__(self,group,token):
        self.group,self.token=group,token
        self.server=None

    def api(self,method,**fields):
        obj=request("https://api.vk.com/method/"+method,
                    dict(fields,access_token=self.token,v="5.199"),True)
        if "response" not in obj:
            code=obj.get("error",{}).get("error_code","?")
            logging.warning("VK %s: код %s", method,code)
            raise VKError(method, obj.get("error", {}))
        return obj["response"]

    def connect(self, keep=False):
        prev=self.server
        self.server=self.api("groups.getLongPollServer",group_id=self.group)
        if keep and prev:
            self.server["ts"]=prev["ts"]

    def poll(self):
        if not self.server:
            self.connect()
        s=self.server
        obj=request(s["server"],dict(act="a_check",key=s["key"],ts=s["ts"],wait=3))
        fail=obj.get("failed")
        if fail==1:
            s["ts"]=obj["ts"]
        elif fail in (2,3):
            self.connect(keep=fail==2)
        elif fail:
            self.server=None
            raise OSError("Long Poll")
        else:
            return obj["updates"],obj["ts"]
        return [],self.server["ts"]

    def send(self,uid,text,rows,rid):
        fields=dict(peer_id=uid,message=text,random_id=rid)
        if rows:
            fields["keyboard"]=keyboard(rows)
        if not self.api("messages.send",**fields):
            raise OSError("Отправка не подтверждена")

def accept(p,event,group,now):
    if event.get("type")!="message_new" or event.get("group_id")!=group:
        return
    m=event.get("object",{}).get("message") or {}
    uid=m.get("from_id")
    if not isinstance(uid,int) or uid<=0 or m.get("peer_id")!=uid or m.get("out"):
        return
    mid=m.get("conversation_message_id") or m.get("id") or event.get("event_id")
    if not mid:
        return
    with p.db as d:
        if not d.execute("INSERT OR IGNORE INTO seen VALUES(?,?)",(f"{group}:{uid}:{mid}",now)).rowcount:
            return
        d.execute("DELETE FROM seen WHERE stamp<?",(now-86400*7,))
        answer,rows=p._reply(uid,m.get("text") or "",now)
        d.execute("INSERT INTO outbox(id,uid,msg,keyboard) VALUES(?,?,?,?)",
                  (ticket(),uid,answer,json.dumps(rows)))

def flush(p,now,send):
    for r in p.db.execute("SELECT * FROM outbox WHERE retry<=? ORDER BY retry,id LIMIT 20",(now,)).fetchall():
        with p.db as d:
            try:
                send(r["uid"],r["msg"],json.loads(r["keyboard"]),r["id"])
            except OSError:
                if r["attempts"]<5:
                    d.execute("UPDATE outbox SET attempts=attempts+1,retry=? WHERE id=?",
                              (now+5*2**r["attempts"],r["id"]))
                    continue
                logging.warning("Ответ недоступен после повторов")
            d.execute("DELETE FROM outbox WHERE id=?",(r["id"],))

def run(p,vk):
    logging.info("Планер запущен. Часовой пояс %s",p.tz)
    while True:
        try:
            p.reminders(int(time.time()),vk.send)
            flush(p,int(time.time()),vk.send)
            events,ts=vk.poll()
            for event in events:
                accept(p,event,vk.group,int(time.time()))
                flush(p,int(time.time()),vk.send)
            vk.server["ts"]=ts
        except (OSError,KeyError,TypeError,ValueError) as e:
            logging.warning("Ошибка связи или ответа %s. Повтор через 5 с.",type(e).__name__)
            time.sleep(5)

def demo(p):
    print("ДЕМО  /  без VK  /  Екатеринбург  /  для выхода введите выход")
    print("Пример: + Сдать проект | через 1 мин")
    def show(uid,msg,rows,rid):
        print("\nПланер ›",msg,flush=True)
        if rows:
            print("   ".join(b for row in rows for b in row),flush=True)
    show(1,*p.reply(1,"начать",int(time.time())),0)
    inbox=queue.Queue()
    def read_lines():
        for line in sys.stdin:
            inbox.put(line)
            if line.strip().lower()=="выход":
                return
        inbox.put("")
    threading.Thread(target=read_lines,daemon=True).start()
    while True:
        p.reminders(int(time.time()),show)
        try:
            line=inbox.get(timeout=1)
        except queue.Empty:
            continue
        if not line or line.strip().lower()=="выход":
            return
        show(1,*p.reply(1,line,int(time.time())),0)

def main():
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO,format="%(levelname)s %(message)s")
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo",action="store_true")
    parser.add_argument("--check",action="store_true")
    args=parser.parse_args()
    if args.demo:
        return demo(Planner(":memory:"))
    group=os.getenv("VK_GROUP_ID") or input("Номер сообщества без минуса: ").strip()
    if not group.isascii() or not group.isdecimal() or int(group)<=0:
        sys.exit("Нужен положительный числовой ID сообщества.")
    token=os.getenv("VK_TOKEN") or getpass.getpass("Ключ сообщества (ввод скрыт): ").strip()
    if not token:
        sys.exit("Пустой ключ.")
    vk=VK(int(group),token)
    if args.check:
        try:
            vk.connect()
            vk.poll()
        except VKError as error:
            sys.exit(explain(vk, error))
        except (OSError,KeyError,ValueError,TypeError):
            sys.exit("Проверка не пройдена. Проверьте сеть, ID, ключ и Long Poll.")
        print("Long Poll отвечает. Проверьте событие message_new и отправьте «Начать» после запуска.")
        return
    run(Planner(os.getenv("DB_PATH","tasks.db"),os.getenv("BOT_TZ","Asia/Yekaterinburg")),vk)

if __name__=="__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
