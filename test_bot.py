import json
import sqlite3
import tempfile
import unittest
from datetime import datetime
from unittest.mock import Mock,patch
from planner import Planner, MENU, WHEN
from bot import accept,flush,VK,keyboard

class Cases(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=tmp.name+"/tasks.db"
        self.p=Planner(self.path)
        self.addCleanup(lambda:self.p.db.close())
        self.t=int(datetime(2026,12,31,17,tzinfo=self.p.tz).timestamp())
        self.send=Mock()
    def say(self,line,uid=1):
        return self.p.reply(uid,line,self.t)[0]
    def add(self):
        return self.say("+ Сдать проект | через 1 мин")
    def tick(self,offset):
        self.p.reminders(self.t+offset,self.send)
    def event(self,**kw):
        m=dict(from_id=1,peer_id=1,conversation_message_id=1,text="+ Алгебра | завтра 12:00")
        m.update(kw)
        accept(self.p,dict(group_id=42,type="message_new",object=dict(message=m)),42,self.t)
    def test_wizard(self):
        self.say("Добавить")
        self.say("Алгебра")
        self.assertIn("Алгебра",self.say("Без напоминания"))
        self.assertNotIn("Алгебра",self.say("Сегодня"))
    def test_quick(self):
        self.assertIn("17:01",self.add())
    def test_year_boundary(self):
        self.assertIn("01.01.2027",self.say("+ Доклад | завтра 18:00"))
        self.assertIn("Доклад",self.say("Завтра"))
        self.assertNotIn("Доклад",self.say("Сегодня"))
    def test_invalid_date(self):
        self.assertIn("Проверьте",self.say("+ Тест | 31.02.2027 10:00"))
        self.assertIn("Тест",self.say("28.02.2027 10:00"))
    def test_past(self):
        self.assertIn("прошло",self.say("+ Тест | сегодня 16:59"))
    def test_nonpositive(self):
        self.assertIn("положительный",self.say("+ Тест | через 0 мин"))
    def test_empty(self):
        self.say("Добавить")
        self.assertIn("текст",self.say(""))
        self.assertIn("180",self.say("я"*181))
    def test_cancel(self):
        self.say("+ черновик")
        self.say("Отмена")
        self.assertNotIn("черновик",self.say("Мои задачи"))
    def test_restart(self):
        self.add()
        self.say("+ Физика")
        self.p.db.close()
        self.p=Planner(self.path)
        self.assertIn("Физика",self.say("сегодня 18:00"))
        self.assertIn("проект",self.say("Сегодня"))
        self.tick(60)
        self.send.assert_called_once()
        self.assertEqual(self.send.call_args.args[:2],(1,"Напоминание №1. Сдать проект"))
    def test_isolation(self):
        self.add()
        for cmd in ["Мои задачи","Выполнить 1","Удалить 1","Перенести 1"]:
            self.assertNotIn("проект",self.say(cmd,2))
        self.assertIn("проект",self.say("Мои задачи"))
    def test_confirm(self):
        self.add()
        self.say("Удалить 1")
        self.say("Отмена")
        self.assertIn("проект",self.say("Мои задачи"))
        self.say("Удалить 1")
        self.say("Да, удалить")
        self.assertNotIn("проект",self.say("Мои задачи"))
        self.tick(60)
        self.send.assert_not_called()
    def test_stats(self):
        self.add()
        self.say("Выполнить")
        self.say("1")
        self.assertIn("1 из 1",self.say("Итоги"))
        self.tick(60)
        self.send.assert_not_called()
    def test_move(self):
        self.add()
        self.say("Перенести 1")
        self.say("через 2 мин")
        self.tick(60)
        self.send.assert_not_called()
        self.tick(120)
        self.send.assert_called_once()
    def test_reminder_once(self):
        self.add()
        self.tick(59)
        self.send.assert_not_called()
        self.tick(60)
        self.tick(61)
        self.send.assert_called_once()
    def test_retry(self):
        self.add()
        self.send.side_effect=[OSError(),None]
        self.tick(60)
        self.tick(74)
        self.assertEqual(self.send.call_count,1)
        self.tick(75)
        self.tick(95)
        self.assertEqual(self.send.call_count,2)
        self.assertEqual(self.send.call_args_list[0],self.send.call_args_list[1])
    def test_stable_number(self):
        self.add()
        self.add()
        self.say("выполнить 1")
        self.assertIn("№2",self.say("Мои задачи"))
    def test_pages(self):
        for i in range(10):
            self.say("+ "+str(i)+"я"*170+" | через 1 мин")
        self.assertLess(len(self.say("мои задачи")),3000)
        self.assertIn("№10",self.say("мои задачи 2"))
    def test_wipe(self):
        self.add()
        self.say("+ Тест | через 1 мин",2)
        self.say("Очистить всё")
        self.say("Да, удалить")
        self.assertIn("0 из 0",self.say("итоги"))
        self.assertIn("Тест",self.say("мои задачи",2))
    def test_old_database(self):
        self.p.db.close()
        with sqlite3.connect(self.path) as d:
            d.execute("DROP TABLE tasks")
            d.execute("CREATE TABLE tasks(id INTEGER PRIMARY KEY,user_id INTEGER,text TEXT,remind_at INTEGER,done INTEGER DEFAULT 0,notified INTEGER DEFAULT 0)")
            d.execute("INSERT INTO tasks(id,user_id,text) VALUES(1,1,'Химия')")
        d.close()
        self.p=Planner(self.path)
        self.assertIn("Химия",self.say("мои задачи"))
    def test_duplicate_event(self):
        self.event()
        self.event()
        self.assertIn("0 из 1",self.say("итоги"))
        flush(self.p,self.t,self.send)
        self.send.assert_called_once()
    def test_ignore_chat(self):
        self.event(peer_id=2000000001)
        self.event(out=1)
        self.assertIn("0 из 0",self.say("итоги"))
    def test_outbox(self):
        self.event()
        self.send.side_effect=[OSError(),None]
        for delay in (0,1,5,100):
            flush(self.p,self.t+delay,self.send)
        self.assertEqual(self.send.call_count,2)
        self.assertEqual(*self.send.call_args_list)
    def test_keyboard(self):
        for rows in [MENU,WHEN]:
            self.assertEqual(len(json.loads(keyboard(rows))["buttons"]),len(rows))
    @patch("bot.request")
    def test_poll(self,request):
        vk=VK(42,"fake")
        request.side_effect=[dict(response=dict(server="https://example.org",key="test",ts="1")),
                             dict(failed=1,ts="2"),dict(failed=2),
                             dict(response=dict(server="https://example.org",key="new",ts="8")),
                             dict(updates=[],ts="3")]
        self.assertEqual(vk.poll(),([],"2"))
        self.assertEqual(vk.poll(),([],"2"))
        self.assertEqual(vk.poll(),([],"3"))
    @patch("bot.request")
    def test_vk_send(self,request):
        vk=VK(42,"fake")
        request.return_value=dict(response=123)
        vk.send(1,"Привет",MENU,1234)
        self.assertEqual(request.call_args.args[1]["random_id"],1234)
        self.assertEqual(request.call_args.args[1]["peer_id"],1)
        request.return_value=dict(error=dict(error_code=901))
        with self.assertLogs(level="WARNING"),self.assertRaises(OSError):
            vk.send(1,"Привет",None,1234)
if __name__=="__main__":
    unittest.main()
