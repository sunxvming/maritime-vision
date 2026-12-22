"""
Inference worker process management API endpoints.

Allows the client to inspect the runtime status of each camera's inference
worker subprocess (running / stopped / crashed) and to start, stop or restart
the subprocess manually.
"""

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from ..dependencies import get_camera_manager, get_process_manager
from ..schemas import success_response, error_response

router = APIRouter()


def _process_result(ipc_id: int, message: str, status_code: int = 200) -> JSONResponse:
    """Build a response containing the current process status of a camera."""
    process_manager = get_process_manager()
    status = process_manager.get_worker_status(ipc_id)
    return JSONResponse(
        status_code=status_code,
        content=success_response(status, message),
    )


async def _get_camera(ipc_id: int):
    camera_manager = get_camera_manager()
    camera = await camera_manager.get_camera_config(str(ipc_id))
    return camera


@router.get("/processes", tags=["Process"], summary="获取所有摄像头识别子进程状态")
async def list_processes():
    camera_manager = get_camera_manager()
    process_manager = get_process_manager()
    ipcs = await camera_manager.get_all_camera_configs()
    items = []
    for ipc in ipcs:
        status = process_manager.get_worker_status(ipc.ipc_id)
        item = dict(status)
        item["ipc_name"] = ipc.ipc_name
        item["ipc_enable"] = ipc.ipc_enable
        items.append(item)
    return success_response({"list": items, "total": len(items)})


@router.get("/ipc/{ipc_id}/process", tags=["Process"], summary="获取摄像头识别子进程状态")
async def get_process_status(ipc_id: int):
    camera = await _get_camera(ipc_id)
    if camera is None:
        return JSONResponse(status_code=404,
                            content=error_response(f"摄像头 {ipc_id} 不存在", 404))
    process_manager = get_process_manager()
    return success_response(process_manager.get_worker_status(ipc_id))


@router.post("/ipc/{ipc_id}/process/start", tags=["Process"], summary="启动摄像头识别子进程")
async def start_process(ipc_id: int):
    camera = await _get_camera(ipc_id)
    if camera is None:
        return JSONResponse(status_code=404,
                            content=error_response(f"摄像头 {ipc_id} 不存在", 404))
    if not camera.enabled:
        return JSONResponse(status_code=400,
                            content=error_response(f"摄像头 {ipc_id} 已禁用，无法启动识别子进程", 400))

    process_manager = get_process_manager()
    if process_manager.is_worker_alive(ipc_id):
        return _process_result(ipc_id, "识别子进程已在运行")

    ok = process_manager.spawn_worker(ipc_id)
    if not ok:
        status = process_manager.get_worker_status(ipc_id)
        message = status.get("last_error") or "启动识别子进程失败"
        return JSONResponse(status_code=500, content=error_response(message, 500))
    return _process_result(ipc_id, "启动成功")


@router.post("/ipc/{ipc_id}/process/stop", tags=["Process"], summary="停止摄像头识别子进程")
async def stop_process(ipc_id: int):
    camera = await _get_camera(ipc_id)
    if camera is None:
        return JSONResponse(status_code=404,
                            content=error_response(f"摄像头 {ipc_id} 不存在", 404))

    process_manager = get_process_manager()
    status = process_manager.get_worker_status(ipc_id)
    if not status.get("alive") and not status.get("desired_running"):
        return _process_result(ipc_id, "识别子进程未运行")

    process_manager.stop_worker(ipc_id)
    return _process_result(ipc_id, "停止成功")


@router.post("/ipc/{ipc_id}/process/restart", tags=["Process"], summary="重启摄像头识别子进程")
async def restart_process(ipc_id: int):
    camera = await _get_camera(ipc_id)
    if camera is None:
        return JSONResponse(status_code=404,
                            content=error_response(f"摄像头 {ipc_id} 不存在", 404))
    if not camera.enabled:
        return JSONResponse(status_code=400,
                            content=error_response(f"摄像头 {ipc_id} 已禁用，无法启动识别子进程", 400))

    process_manager = get_process_manager()
    ok = process_manager.restart_worker(ipc_id)
    if not ok:
        status = process_manager.get_worker_status(ipc_id)
        message = status.get("last_error") or "重启识别子进程失败"
        return JSONResponse(status_code=500, content=error_response(message, 500))
    return _process_result(ipc_id, "重启成功")
