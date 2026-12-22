"""
Process manager: spawns, monitors, and restarts inference worker child processes.
One process per enabled camera; crashed workers are automatically restarted
unless they were stopped manually.

In addition to owning the OS processes, the manager keeps a per-camera
WorkerState so that callers (HTTP API, UI) can inspect whether a worker is
running, stopped, or crashed.
"""

import asyncio
import multiprocessing
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, List, Optional

from .utils import get_logger
from .worker.inference_worker import run_inference_worker


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


@dataclass
class WorkerState:
    """Runtime state of a camera's inference worker process."""

    ipc_id: int
    process: Optional[multiprocessing.Process] = None
    desired_running: bool = False
    status: str = "stopped"  # running | stopped | crashed
    exit_code: Optional[int] = None
    crash_count: int = 0
    started_at: Optional[str] = None
    stopped_at: Optional[str] = None
    last_crash_time: Optional[str] = None
    last_error: Optional[str] = None

    def to_dict(self) -> dict:
        pid = self.process.pid if self.process is not None and self.status == "running" else None
        return {
            "ipc_id": self.ipc_id,
            "status": self.status,
            "alive": self.status == "running",
            "pid": pid,
            "exit_code": self.exit_code,
            "crash_count": self.crash_count,
            "desired_running": self.desired_running,
            "started_at": self.started_at,
            "stopped_at": self.stopped_at,
            "last_crash_time": self.last_crash_time,
            "last_error": self.last_error,
        }


class ProcessManager:
    """
    Owns the lifecycle of all inference worker child processes.

    spawn_worker / stop_worker / restart_worker are synchronous so that API
    route handlers (running in the asyncio event loop) can call them without
    awaiting — child-process operations (start/terminate/join) are short-lived
    enough to be safe on the event loop thread.
    """

    MONITOR_INTERVAL = 10  # seconds between liveness checks

    def __init__(self, config_path: str, relay_host: str, relay_port: int) -> None:
        self._config_path = config_path
        self._relay_host = relay_host
        self._relay_port = relay_port
        self._workers: Dict[int, WorkerState] = {}
        self._running = False
        self._monitor_task: Optional[asyncio.Task] = None
        self.logger = get_logger()

    # ------------------------------------------------------------------
    # Startup / shutdown
    # ------------------------------------------------------------------

    async def start_all(self, camera_repository) -> None:
        """Spawn one worker for every enabled camera record in the DB."""
        cameras = await camera_repository.get_all(enabled_only=True)
        for cam in cameras:
            if cam.ipc_id is not None:
                self.spawn_worker(cam.ipc_id)
        self.logger.info(
            f"ProcessManager: spawned {len(self.get_alive_workers())} worker(s)"
        )

        self._running = True
        self._monitor_task = asyncio.create_task(self._monitor_loop())

    async def stop_all(self) -> None:
        """Terminate all worker processes and cancel the monitor task."""
        self._running = False
        if self._monitor_task:
            self._monitor_task.cancel()
            try:
                await self._monitor_task
            except asyncio.CancelledError:
                pass

        for ipc_id in list(self._workers.keys()):
            self.stop_worker(ipc_id)
        self.logger.info("ProcessManager: all workers stopped")

    # ------------------------------------------------------------------
    # Process cleanup helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _dispose_process(process: Optional[multiprocessing.Process]) -> None:
        """Release OS handles of an already exited process object."""
        if process is None:
            return
        try:
            if not process.is_alive():
                process.close()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # State helpers
    # ------------------------------------------------------------------

    def _get_state(self, ipc_id: int) -> WorkerState:
        st = self._workers.get(ipc_id)
        if st is None:
            st = WorkerState(ipc_id=ipc_id)
            self._workers[ipc_id] = st
        return st

    def _sync_process_state(self, st: WorkerState) -> None:
        """Synchronize the stored state with the actual OS process liveness."""
        p = st.process
        if p is not None:
            if p.is_alive():
                st.status = "running"
                return

            # Process exists but is no longer alive
            st.exit_code = p.exitcode
            if st.desired_running:
                # Unexpected death — only record the crash once
                if st.status != "crashed":
                    st.status = "crashed"
                    st.last_crash_time = _now_str()
                    st.crash_count += 1
                    self.logger.warning(
                        f"Worker cam{st.ipc_id} (pid={p.pid}) died unexpectedly "
                        f"(exitcode={st.exit_code})"
                    )
            else:
                st.status = "stopped"
                if not st.stopped_at:
                    st.stopped_at = _now_str()
            # Release OS handles for the dead process and drop the reference
            self._dispose_process(p)
            st.process = None
            return

        # No process handle
        if st.desired_running and st.status != "crashed":
            # Should normally not happen (spawn failures set 'crashed' directly),
            # but keep the state consistent if it does.
            st.status = "crashed"
            st.last_crash_time = _now_str()
            st.crash_count += 1

    # ------------------------------------------------------------------
    # Per-worker controls (synchronous — safe to call from event loop)
    # ------------------------------------------------------------------

    def spawn_worker(self, ipc_id: int) -> bool:
        """Spawn a new inference worker process for the given camera.

        Returns True if the worker is running after this call.
        """
        st = self._get_state(ipc_id)
        self._sync_process_state(st)

        existing = st.process
        if existing is not None and existing.is_alive():
            st.desired_running = True
            st.status = "running"
            self.logger.warning(f"Worker cam{ipc_id} already running (pid={existing.pid})")
            return True

        try:
            p = multiprocessing.Process(
                target=run_inference_worker,
                args=(ipc_id, self._config_path, self._relay_host, self._relay_port),
                daemon=True,
                name=f"inference-cam{ipc_id}",
            )
            p.start()
        except Exception as e:
            st.process = None
            st.desired_running = True
            st.status = "crashed"
            st.exit_code = None
            st.last_error = str(e)
            st.last_crash_time = _now_str()
            st.crash_count += 1
            self.logger.error(f"Failed to spawn worker cam{ipc_id}: {e}")
            return False

        st.process = p
        st.desired_running = True
        st.status = "running"
        st.exit_code = None
        st.last_error = None
        st.started_at = _now_str()
        st.stopped_at = None
        self.logger.info(f"Spawned worker cam{ipc_id} (pid={p.pid})")
        return True

    def stop_worker(self, ipc_id: int) -> None:
        """Terminate the worker for the given camera and mark it manually stopped.

        Manually stopped workers are not auto-restarted by the monitor loop.
        """
        st = self._get_state(ipc_id)
        st.desired_running = False
        p = st.process
        if p is not None:
            if p.is_alive():
                p.terminate()
                p.join(timeout=5)
                if p.is_alive():
                    p.kill()
                    p.join(timeout=2)
            st.exit_code = p.exitcode
            self._dispose_process(p)
        st.process = None
        st.status = "stopped"
        st.last_error = None
        st.stopped_at = _now_str()
        self.logger.info(f"Stopped worker cam{ipc_id}")

    def restart_worker(self, ipc_id: int) -> bool:
        """Stop and re-spawn the worker for the given camera."""
        self.stop_worker(ipc_id)
        return self.spawn_worker(ipc_id)

    def is_worker_alive(self, ipc_id: int) -> bool:
        """Return True if the worker process for the given camera is running."""
        st = self._workers.get(ipc_id)
        if st is None:
            return False
        self._sync_process_state(st)
        return st.status == "running"

    def get_alive_workers(self) -> List[int]:
        """Return IDs of cameras whose worker processes are currently alive."""
        return [
            ipc_id for ipc_id in list(self._workers.keys())
            if self.is_worker_alive(ipc_id)
        ]

    def get_worker_status(self, ipc_id: int) -> dict:
        """Return the runtime status dict for one camera's worker."""
        st = self._workers.get(ipc_id)
        if st is None:
            return WorkerState(ipc_id=ipc_id).to_dict()
        self._sync_process_state(st)
        return st.to_dict()

    def get_all_worker_statuses(self) -> List[dict]:
        """Return runtime status dicts for all known workers."""
        return [self.get_worker_status(ipc_id) for ipc_id in list(self._workers.keys())]

    # ------------------------------------------------------------------
    # Monitor loop
    # ------------------------------------------------------------------

    async def _monitor_loop(self) -> None:
        """Restart any worker processes that have exited unexpectedly."""
        while self._running:
            try:
                await asyncio.sleep(self.MONITOR_INTERVAL)
                for ipc_id, st in list(self._workers.items()):
                    self._sync_process_state(st)
                    # Only auto-restart workers that are supposed to be running
                    # (manually stopped workers have desired_running == False).
                    if st.desired_running and st.status == "crashed":
                        self.logger.warning(
                            f"Worker cam{ipc_id} is down (exitcode={st.exit_code}), restarting"
                        )
                        self.spawn_worker(ipc_id)
            except asyncio.CancelledError:
                break
            except Exception as e:
                self.logger.error(f"ProcessManager monitor error: {e}")
