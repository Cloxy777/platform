"""Owner-only read helper, run with telegram-mcp's own Python (it needs telethon).

    <server-dir>/.venv/Scripts/python.exe -I _admin_probe.py chats [--filter TEXT] [--shared]
    <server-dir>/.venv/Scripts/python.exe -I _admin_probe.py topics <chat-id> [--shared]

Prints JSON lines to stdout. Reads only (dialog list, forum topics). Never
prints credentials. Takes telegram-mcp's own session lock (exclusive unless
--shared) so it cannot collide with a running server's connection.
"""
import asyncio
import json
import os
import sys


async def run(args):
    from telethon import TelegramClient, utils
    from telethon.sessions import StringSession
    from telegram_mcp.singleton import SessionLock, session_identity

    client = TelegramClient(
        StringSession(os.environ["TELEGRAM_SESSION_STRING"]),
        int(os.environ["TELEGRAM_API_ID"]),
        os.environ["TELEGRAM_API_HASH"],
    )
    lock = SessionLock("default", session_identity(client))
    lock.acquire(grace_seconds=3, shared="--shared" in args)
    await client.connect()
    try:
        if not await client.is_user_authorized():
            print("session not authorized", file=sys.stderr)
            return 1
        if args[0] == "chats":
            flt = ""
            if "--filter" in args:
                flt = args[args.index("--filter") + 1].lower()
            async for d in client.iter_dialogs():
                title = d.name or ""
                if flt and flt not in title.lower():
                    continue
                e = d.entity
                print(json.dumps({
                    "id": utils.get_peer_id(e),
                    "title": title,
                    "username": getattr(e, "username", None),
                    "forum": bool(getattr(e, "forum", False)),
                    "self": bool(getattr(e, "is_self", False)),
                }))
        elif args[0] == "topics":
            from telethon.tl.functions.messages import GetForumTopicsRequest
            await client.get_dialogs()  # fill the entity cache
            ent = await client.get_entity(int(args[1]))
            res = await client(GetForumTopicsRequest(peer=ent, offset_date=None, offset_id=0, offset_topic=0, limit=100))
            for t in res.topics:
                print(json.dumps({"topic": t.id, "title": getattr(t, "title", "")}))
        else:
            return 2
    finally:
        await client.disconnect()
        lock.release()
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(2)
    sys.exit(asyncio.run(run(sys.argv[1:])))
