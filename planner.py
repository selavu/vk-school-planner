"""Общая логика для ВКонтакте и локальной демонстрации. Python 3.10+."""
import re
import secrets
import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

MENU = [["Добавить", "Мои задачи"], ["Сегодня", "Завтра"], ["Выполнить", "Перенести"],
        ["Удалить", "Итоги"], ["Помощь"]]
CANCEL = [["Отмена"]]
WHEN = [["Через 1 мин", "Через 15 мин"], ["Завтра 18:00"], ["Без напоминания"], *CANCEL]
PROMPT = ("Когда напомнить? Например, «через 1 мин», «завтра 18:00» или "
          "«25.12.2027 16:30». Можно выбрать «Без напоминания».")
HELP = ("Я веду личный список учебных дел. Нажмите «Добавить» или напишите "
        "«+ Сдать проект | завтра 18:00». В списке у каждой задачи постоянный номер. "
        "Например, «выполнить 3» или «перенести 3». Команда «Отмена» прерывает диалог. "
        "«Очистить всё» удаляет ваши задачи после подтверждения. "
        "Не записывайте пароли и личные сведения. ")

def parse_time(value, now, tz):
    s = value.strip().lower()
    if s == "без напоминания":
        return None
    m = re.fullmatch(r"через\s+([0-9]{1,4})\s*(мин(?:ут[уы]?)?|ч(?:ас(?:а|ов)?)?)", s)
    if m:
        amount = int(m[1])
        if amount < 1:
            raise ValueError("Укажите положительный интервал.")
        return now + amount * (60 if m[2].startswith("м") else 3600)
    try:
        if s.startswith(("сегодня ", "завтра ")):
            day, hm = s.split(maxsplit=1)
            date = datetime.fromtimestamp(now, tz).date() + timedelta(days=int(day == "завтра"))
            dt = datetime.combine(date, datetime.strptime(hm, "%H:%M").time())
        else:
            dt = datetime.strptime(s, "%d.%m.%Y %H:%M")
        ts = int(dt.replace(tzinfo=tz).timestamp())
        if datetime.fromtimestamp(ts, tz).replace(tzinfo=None) != dt:
            raise ValueError
    except (OverflowError, ValueError, OSError):
        raise ValueError("Проверьте дату и время. " + PROMPT) from None
    if ts <= now:
        raise ValueError("Это время уже прошло. Выберите другое.")
    return ts

def ticket():
    return secrets.randbelow(2147483646) + 1

class Planner:
    def __init__(self, path, zone="Asia/Yekaterinburg"):
        self.tz = ZoneInfo(zone)
        self.db = d = sqlite3.connect(path, timeout=10)
        d.row_factory = sqlite3.Row
        d.executescript("""
        CREATE TABLE IF NOT EXISTS tasks(
          id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
          text TEXT NOT NULL, remind_at INTEGER, done INTEGER NOT NULL DEFAULT 0,
          notified INTEGER NOT NULL DEFAULT 0);
        CREATE INDEX IF NOT EXISTS by_owner ON tasks(user_id,done,id);
        CREATE INDEX IF NOT EXISTS by_time ON tasks(done,notified,remind_at);
        CREATE TABLE IF NOT EXISTS dialog(uid INTEGER PRIMARY KEY,step TEXT,arg TEXT);
        CREATE TABLE IF NOT EXISTS seen(event TEXT PRIMARY KEY, stamp INTEGER);
        CREATE TABLE IF NOT EXISTS outbox(id INTEGER PRIMARY KEY,uid INTEGER,msg TEXT,
          keyboard TEXT, retry INTEGER DEFAULT 0, attempts INTEGER DEFAULT 0);
        """)
        cols = {r[1] for r in d.execute("PRAGMA table_info(tasks)")}
        with d:
            for col in ("rid", "attempts", "retry"):
                if col not in cols:
                    d.execute(f"ALTER TABLE tasks ADD COLUMN {col} INTEGER DEFAULT 0")
            for row in d.execute("SELECT id FROM tasks WHERE rid=0"):
                d.execute("UPDATE tasks SET rid=? WHERE id=?", (ticket(),row[0]))

    def fmt(self, ts):
        return datetime.fromtimestamp(ts, self.tz).strftime("%d.%m.%Y %H:%M") if ts else "без напоминания"

    def listing(self, uid, name, now, page=1):
        where = "user_id=? AND done=0"
        params = [uid]
        if name in ("сегодня","завтра"):
            start = datetime.fromtimestamp(now,self.tz).replace(hour=0,minute=0,second=0,microsecond=0)
            if name == "завтра":
                start += timedelta(days=1)
            where += " AND remind_at>=? AND remind_at<?"
            params += [int(start.timestamp()),int((start+timedelta(days=1)).timestamp())]
        rows = self.db.execute("SELECT * FROM tasks WHERE "+where+
            " ORDER BY remind_at IS NULL,remind_at,id LIMIT 9 OFFSET ?", (*params, (page-1)*8)).fetchall()
        if not rows:
            return "В этом списке пока нет задач.", MENU
        lines = [f"{name.capitalize()} · стр. {page}"]
        for r in rows[:8]:
            flag = " · время прошло" if r['remind_at'] and r['remind_at'] <= now else ""
            lines.append(f"№{r['id']}  {r['text']}\n{self.fmt(r['remind_at'])}{flag}")
        nav = [f"{name.capitalize()} {p}" for p in (page-1,page+1)
               if 0 < p < page or (p>page and len(rows)>8)]
        return "\n\n".join(lines), ([nav]+MENU if nav else MENU)

    def reply(self, uid, raw, now):
        with self.db:
            return self._reply(uid, raw, now)

    def _reply(self, uid, raw, now):
        d = self.db
        def state(step="",arg=""):
            if step:
                d.execute("INSERT OR REPLACE INTO dialog VALUES(?,?,?)",(uid,step,str(arg)))
            else:
                d.execute("DELETE FROM dialog WHERE uid=?",(uid,))
        def task(i):
            return d.execute("SELECT * FROM tasks WHERE user_id=? AND id=? AND done=0",(uid,i)).fetchone()
        def add(title,ts):
            i = d.execute("INSERT INTO tasks(user_id,text,remind_at,rid) VALUES(?,?,?,?)",
                          (uid,title,ts,ticket())).lastrowid
            state()
            return f"Записал №{i}. {title}\n{self.fmt(ts)}", MENU
        text = " ".join(raw.split())
        cmd = text.lower().lstrip("➕📋✅🗑️❌ /")
        step,arg = d.execute("SELECT step,arg FROM dialog WHERE uid=?",(uid,)).fetchone() or ("","")
        if cmd in ("начать","start","меню","помощь","привет","отмена"):
            state()
            return ("Отменено." if cmd=="отмена" else HELP+"Часовой пояс: "+self.tz.key), MENU
        if not text:
            return "Пришлите текст или нажмите «Меню».", CANCEL if step else MENU
        if step in ("confirm","wipe"):
            if cmd!="да, удалить":
                return "Для удаления нажмите «Да, удалить» или «Отмена».", [["Да, удалить"],*CANCEL]
            state()
            if step=="wipe":
                d.execute("DELETE FROM tasks WHERE user_id=?",(uid,))
                d.execute("DELETE FROM outbox WHERE uid=?",(uid,))
                return "Ваш список и история задач удалены.",MENU
            d.execute("DELETE FROM tasks WHERE user_id=? AND id=? AND done=0",(uid,arg))
            return f"Задача №{arg} удалена.",MENU
        if step in ("time","move"):
            try:
                ts = parse_time(text,now,self.tz)
            except ValueError as e:
                return str(e), WHEN
            if step=="time":
                return add(arg,ts)
            state()
            if not task(arg):
                return "Активная задача не найдена.",MENU
            d.execute("""UPDATE tasks SET remind_at=?,rid=?,notified=0,retry=0,attempts=0
                      WHERE user_id=? AND id=? AND done=0""",(ts,ticket(),uid,arg))
            return f"Обновил №{arg}. {self.fmt(ts)}",MENU
        if step=="title" or (not step and text.startswith("+")):
            title,sep,when = text.lstrip("+").partition("|") if not step else (text,"","")
            title=title.strip()
            if not 1<=len(title)<=180:
                return "Напишите название длиной от 1 до 180 символов.", CANCEL if step else MENU
            if sep:
                try:
                    return add(title,parse_time(when,now,self.tz))
                except ValueError as e:
                    state("time",title)
                    return str(e),WHEN
            state("time",title)
            return PROMPT,WHEN
        if cmd=="добавить" and not step:
            state("title")
            return "Что нужно сделать?",CANCEL
        if cmd in ("очистить все","очистить всё") and not step:
            state("wipe")
            return "Удалить все ваши задачи, включая выполненные?",[["Да, удалить"],*CANCEL]
        if cmd=="итоги" and not step:
            total,done = d.execute("SELECT count(*),coalesce(sum(done),0) FROM tasks WHERE user_id=?",(uid,)).fetchone()
            return f"Выполнено: {done} из {total}. Осталось: {total-done}.",MENU
        m = re.fullmatch(r"(мои задачи|сегодня|завтра)(?: ([1-9][0-9]{0,5}))?",cmd)
        if m and not step:
            return self.listing(uid,m[1],now,int(m[2] or 1))
        m = re.fullmatch(r"(выполнить|удалить|перенести)(?: [№#]?([0-9]{1,18}))?",cmd)
        if step or m:
            action = step or m[1]
            number = cmd.lstrip("№#") if step else m[2]
            if not number:
                listing,_ = self.listing(uid,"мои задачи",now)
                if "№" not in listing:
                    return listing,MENU
                state(action)
                return "Введите постоянный номер задачи.\n"+listing,CANCEL
            row = task(int(number)) if re.fullmatch("[0-9]{1,18}",number) else None
            if not row:
                return "Такой активной задачи нет. Проверьте номер.",CANCEL if step else MENU
            i=row["id"]
            if action=="выполнить":
                d.execute("UPDATE tasks SET done=1 WHERE user_id=? AND id=?",(uid,i))
                state()
                return f"Выполнено №{i}. "+row["text"],MENU
            if action=="перенести":
                state("move",i)
                return PROMPT,WHEN
            state("confirm",i)
            return f"Удалить №{i} «{row['text']}»?",[["Да, удалить"],*CANCEL]
        return "Не понял команду. Нажмите «Помощь».",MENU

    def reminders(self, now, send):
        rows = self.db.execute("""SELECT * FROM tasks WHERE done=0 AND notified=0
            AND remind_at<=? AND retry<=? ORDER BY remind_at LIMIT 20""",(now,now)).fetchall()
        for r in rows:
            with self.db:
                try:
                    send(r["user_id"], f"Напоминание №{r['id']}. {r['text']}", None, r["rid"])
                except OSError:
                    wait = min(3600, 15 * 2**min(r['attempts'],8))
                    self.db.execute("UPDATE tasks SET retry=?, attempts=attempts+1 WHERE id=?",(now+wait,r["id"]))
                else:
                    self.db.execute("UPDATE tasks SET notified=1 WHERE id=?",(r["id"],))
