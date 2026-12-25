"""Kalici isci surecleri.

OCR (onnxruntime + Tesseract) ve EKG (torch + SciPy) ayri sureclerde calisir:
  * canli goruntu, OCR ve EKG birbirini bloke etmez (GIL yok),
  * OpenMP/DLL cakismalari (torch + onnxruntime + sklearn ayni surecte kilitleniyordu) olusmaz,
  * model bir kez yuklenir; surec coker ya da takilirsa yalnizca o servis yeniden baslar.
"""

from __future__ import annotations

import importlib
import multiprocessing as mp
import threading
import time
import traceback


class WorkerError(RuntimeError):
    pass


def _serve(conn, factory: str, kwargs: dict) -> None:
    import signal

    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl+C'yi ana surec yonetir
    try:
        mod, cls = factory.split(":")
        obj = getattr(importlib.import_module(mod), cls)(**kwargs)
        conn.send(("ready", None))
    except BaseException as e:
        conn.send(("fatal", f"{e!r}\n{traceback.format_exc()[-1500:]}"))
        return
    while True:
        try:
            msg = conn.recv()
        except (EOFError, OSError):
            return
        if msg is None:
            return
        name, args, kw = msg
        try:
            conn.send(("ok", getattr(obj, name)(*args, **kw)))
        except BaseException as e:
            conn.send(("err", f"{e!r}\n{traceback.format_exc()[-1500:]}"))


class Worker:
    def __init__(self, name: str, factory: str, start_timeout: float = 240, **kwargs) -> None:
        self.name, self.factory, self.kwargs, self.start_timeout = name, factory, kwargs, start_timeout
        self._ctx = mp.get_context("spawn")
        self._lock = threading.Lock()
        self._proc = None
        self._conn = None
        self.state, self.error, self.restarts, self.last_ms, self.started = "stopped", None, 0, None, None
        self._stopping, self._fails, self._tried = False, 0, 0.0

    def start_async(self) -> None:
        threading.Thread(target=self._start_locked, daemon=True, name=f"start-{self.name}").start()

    def revive(self) -> bool:
        """Surec olduyse / takildigi icin kapatildiysa arka planda yeniden baslat. True: baslatma tetiklendi.

        Eskiden surec ancak bir sonraki analiz isteginde yeniden kuruluyordu: isinma cagrisi zaman asimina
        ugrayinca EKG servisi kapali kaldi ve ilk EKG ~12 sn soguk baslangic odedi (2026-12-25). Art arda
        acilamiyorsa (model eksik vb.) denemeler seyreklesir.
        """
        dead = self.state in ("error", "stopped") or (self.state == "ready" and (self._proc is None or not self._proc.is_alive()))
        wait = min(120.0, 5.0 * 2 ** self._fails) if self._fails else 0.0  # yalnizca ACILAMAYAN surec icin bekleme
        if self._stopping or not dead or self._lock.locked() or time.time() - self._tried < wait:
            return False
        self.start_async()
        return True

    def _start_locked(self) -> None:
        with self._lock:
            try:
                self._ensure()
            except WorkerError:
                pass  # durum health'te gorunur

    def _ensure(self) -> None:
        if self._proc is not None and self._proc.is_alive() and self.state == "ready":
            return
        if self._proc is not None or self.state == "error":
            self._kill()
            self.restarts += 1
        self.state, self.error, t0 = "starting", None, time.time()
        self._tried = t0
        self._conn, child = self._ctx.Pipe()
        self._proc = self._ctx.Process(target=_serve, args=(child, self.factory, self.kwargs), daemon=True, name=f"hv-{self.name}")
        self._proc.start()
        child.close()
        try:
            tag, val = self._recv(self.start_timeout)
        except WorkerError as e:
            self.state, self.error, self._fails = "error", str(e), self._fails + 1
            self._kill()
            raise
        if tag != "ready":
            self.state, self.error, self._fails = "error", val, self._fails + 1
            self._kill()
            raise WorkerError(f"{self.name} baslatilamadi: {val}")
        self.state, self.started, self._fails = "ready", round(time.time() - t0, 1), 0

    def _recv(self, timeout: float):
        end = time.time() + timeout
        while time.time() < end:
            if self._conn.poll(0.25):
                try:
                    return self._conn.recv()
                except (EOFError, OSError):
                    raise WorkerError(f"{self.name} sureci beklenmedik bicimde kapandi") from None
            if not self._proc.is_alive() and not self._conn.poll(0):
                raise WorkerError(f"{self.name} sureci kapandi (kod {self._proc.exitcode})")
        raise WorkerError(f"{self.name} zaman asimi ({timeout:.0f} sn)")

    def call(self, method: str, *args, timeout: float = 120, **kw):
        """Bloklayan cagri (is parcacigindan ya da asyncio.to_thread ile kullan)."""
        with self._lock:
            self._ensure()
            t0 = time.perf_counter()
            try:
                self._conn.send((method, args, kw))
                tag, val = self._recv(timeout)
            except (WorkerError, OSError) as e:
                self.state, self.error = "error", str(e)
                self._kill()
                raise WorkerError(str(e)) from None
            self.last_ms = int((time.perf_counter() - t0) * 1000)
        if tag != "ok":
            self.error = val
            raise WorkerError(val)
        return val

    def _kill(self) -> None:
        p, self._proc = self._proc, None
        if p is not None and p.is_alive():
            p.terminate()
            p.join(3)

    def stop(self) -> None:
        self._stopping = True
        try:
            if self._conn is not None:
                self._conn.send(None)
        except OSError:
            pass
        self._kill()
        self.state = "stopped"

    def health(self) -> dict:
        alive = self._proc is not None and self._proc.is_alive()
        return {"ready": self.state == "ready" and alive, "state": self.state if alive or self.state in ("error", "starting") else "stopped",
                "error": (self.error or "").splitlines()[0] if self.error else None, "restarts": self.restarts, "last_ms": self.last_ms,
                "load_s": self.started}
