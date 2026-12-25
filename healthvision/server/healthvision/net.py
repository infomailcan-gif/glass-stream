"""Windows'ta dinleme kapisini acik tutar.

asyncio (Proactor), kabul edilmekte olan bir baglanti koparsa (WinError 64 vb.) DINLEYEN soketi kapatir: sunucu
calisir gorunur ama telefon bir daha baglanamaz. Burada yalnizca o tek baglanti dusurulur ve dinleme surer.
"""
from __future__ import annotations

import asyncio

DROPPED = {64, 121, 1236, 10054}  # karsi taraf kabul sirasinda koptu; dinleyen soket saglam


def keep_listening(loop: asyncio.AbstractEventLoop, log=lambda **k: None) -> bool:
    pro = getattr(loop, "_proactor", None)
    if pro is None:
        return False
    real = pro.accept

    def accept(sock):
        out, cur = loop.create_future(), None

        def arm() -> None:
            nonlocal cur
            if out.done():
                return
            try:
                cur = real(sock)
            except OSError as e:
                out.set_exception(e)
                return
            cur.add_done_callback(done)

        def done(f) -> None:
            if f.cancelled():
                out.cancel()
                return
            e = f.exception()
            if out.done():
                if e is None:
                    f.result()[0].close()
            elif e is None:
                out.set_result(f.result())
            elif isinstance(e, OSError) and getattr(e, "winerror", None) in DROPPED and sock.fileno() != -1:
                log(error=str(e)[:120])
                loop.call_later(0.05, arm)
            else:
                out.set_exception(e)

        out.add_done_callback(lambda o: cur.cancel() if o.cancelled() and cur is not None else None)
        arm()
        return out

    pro.accept = accept
    return True