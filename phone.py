"""Phone bridge: what Phone Link mirrors from your phone (notifications, messages, calls), read from Windows' own
notification store. Read-only and local: nothing leaves the PC."""
import os
import re
import sqlite3
import xml.etree.ElementTree as ET

DB = os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Windows\Notifications\wpndatabase.db")
PHONE_LINK = "Microsoft.YourPhone_8wekyb3d8bbwe!"
SKIP = {"com", "org", "net", "in", "android", "app", "apps", "mobile", "google", "samsung", "sec", "id", "user"}
NAMES = {"whatsapp": "WhatsApp", "linkedin": "LinkedIn", "youtube": "YouTube", "phonepe": "PhonePe",
         "paisa": "Google Pay", "gms": "Google", "appmanager": "Phone Link", "myjio": "MyJio"}


def app_name(handler):
    """'…!YourPhoneNotifications_com.whatsapp' -> 'WhatsApp'; Phone Link's own toasts -> 'Messages' etc."""
    tail = handler[len(PHONE_LINK):] if handler.startswith(PHONE_LINK) else handler
    if not tail.startswith("YourPhoneNotifications_"):
        return {"YourPhoneMessages": "Messages", "App": "Phone"}.get(tail, "Phone Link")
    parts = [p for p in tail.split("_", 1)[1].split(".") if p.lower() not in SKIP]
    word = (parts[0] if parts else tail.split(".")[-1]).lower()
    return NAMES.get(word, word.capitalize())


def parse(payload):
    """(title, body, is_call) from a toast's XML."""
    text = payload.decode("utf-8", "replace") if isinstance(payload, bytes) else (payload or "")
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return "", "", False
    lines = [t.text.strip() for t in root.iter("text") if t.text and t.text.strip()]
    call = root.get("scenario") == "incomingCall" or bool(re.search(r"incoming call", text, re.I))
    return (lines[0] if lines else ""), " · ".join(lines[1:3]), call


class Bridge:
    def __init__(self, db=DB):
        self.db, self.last_id, self.items = db, None, []   # items: newest first, dicts

    def poll(self):
        """New Phone Link toasts since the last poll (oldest first). The first poll only fills the list."""
        if not os.path.exists(self.db):
            return []
        try:
            con = sqlite3.connect("file:" + self.db.replace("\\", "/") + "?mode=ro", uri=True, timeout=1)
            try:
                rows = con.execute(
                    "SELECT n.Id, h.PrimaryId, n.Payload, n.ArrivalTime FROM Notification n JOIN NotificationHandler h "
                    "ON n.HandlerId = h.RecordId WHERE h.PrimaryId LIKE ? AND n.Type = 'toast' AND n.Id > ? "
                    "ORDER BY n.Id", (PHONE_LINK + "%", self.last_id or 0)).fetchall()
            finally:
                con.close()
        except sqlite3.Error:
            return []
        new = []
        for nid, handler, payload, arrived in rows:
            title, body, call = parse(payload)
            if title or body:
                new.append({"id": nid, "app": app_name(handler), "title": title, "body": body, "call": call,
                            "t": (arrived or 0) / 1e7 - 11644473600})   # FILETIME -> unix seconds
        first = self.last_id is None
        if rows:
            self.last_id = rows[-1][0]
        elif first:
            self.last_id = 0
        self.items = (list(reversed(new)) + self.items)[:30]
        return [] if first else new


if __name__ == "__main__":   # self-check on a fake store
    import tempfile
    path = os.path.join(tempfile.mkdtemp(), "wpn.db")
    con = sqlite3.connect(path)
    con.executescript("CREATE TABLE NotificationHandler (RecordId INTEGER, PrimaryId TEXT);"
                      "CREATE TABLE Notification (Id INTEGER, HandlerId INTEGER, Type TEXT, Payload BLOB, ArrivalTime INTEGER);")
    con.execute("INSERT INTO NotificationHandler VALUES (1, ?), (2, 'Other.App')",
                (PHONE_LINK + "YourPhoneNotifications_com.whatsapp",))
    toast = "<toast><visual><binding><text>Sam</text><text>See you at 6</text></binding></visual></toast>"
    con.execute("INSERT INTO Notification VALUES (1, 1, 'toast', ?, 133000000000000000), (2, 2, 'toast', ?, 0)",
                (toast.encode(), toast.encode()))
    con.commit()
    b = Bridge(path)
    assert b.poll() == [] and len(b.items) == 1 and b.items[0]["app"] == "WhatsApp", b.items
    con.execute("INSERT INTO Notification VALUES (3, 1, 'toast', ?, 0)",
                ('<toast scenario="incomingCall"><visual><binding><text>Mum</text></binding></visual></toast>',))
    con.commit()
    new = b.poll()
    assert len(new) == 1 and new[0]["call"] and new[0]["title"] == "Mum", new
    assert app_name(PHONE_LINK + "YourPhoneNotifications_com.instagram.android") == "Instagram"
    con.close()
    print("phone ok")
