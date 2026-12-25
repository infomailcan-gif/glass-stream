"""Kabul sirasinda kopan baglanti dinleme kapisini kapatmamali (telefon bir daha baglanamiyordu)."""
import asyncio
import sys

import pytest

from healthvision.net import keep_listening


@pytest.mark.skipif(sys.platform != "win32", reason="yalniz Windows Proactor")
@pytest.mark.parametrize("fixed", [False, True])
def test_dropped_accept_does_not_close_the_port(fixed):
    async def run():
        loop, n, logged = asyncio.get_running_loop(), 0, []
        loop.set_exception_handler(lambda *_: None)
        real = loop._proactor.accept

        def flaky(sock):  # ilk kabul, telefondaki gibi WinError 64 ile duser
            nonlocal n
            n += 1
            if n > 1:
                return real(sock)
            f = loop.create_future()
            f.set_exception(OSError(None, "ag adi gecersiz", None, 64))
            return f

        loop._proactor.accept = flaky
        if fixed:
            assert keep_listening(loop, lambda **k: logged.append(k))

        async def hello(r, w):
            w.write(b"ok")
            await w.drain()
            w.close()

        s = await asyncio.start_server(hello, "127.0.0.1", 0)
        port = s.sockets[0].getsockname()[1]
        await asyncio.sleep(0.2)
        try:
            for _ in range(3):
                r, w = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), 3)
                assert await asyncio.wait_for(r.read(), 3) == b"ok"
                w.close()
            return True, logged
        except OSError:
            return False, logged
        finally:
            s.close()

    ok, logged = asyncio.run(run())
    assert ok is fixed and len(logged) == int(fixed)