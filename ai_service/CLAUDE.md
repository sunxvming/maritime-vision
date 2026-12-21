# CLAUDE.md

本文件为 Claude Code 在此代码仓库中工作时提供指导。

## 命令

```bash
# 运行服务
python main.py

# 运行模型冒烟测试（独立脚本，非 pytest）
python tests/test_phone.py
python tests/test_fire_smoke.py
python tests/test_ppe.py      # 头盔 / 救生衣 / 工作服
# 每个测试接受 --image <path> --show 参数；输出图片保存到 tests/output/

# 下载 / 检查模型文件
python tools/download_models.py         # 下载所有模型到 models/pt/
python tools/download_models.py --list  # 显示下载状态

# 安装依赖
pip install -r requirements.txt
# 注意：sophon.sail（BM1688 SDK）不在 PyPI 上；需在 BM1688 硬件上单独安装
```

交互式 API 文档（服务运行时）：`http://127.0.0.1:9001/docs`

## 架构

### 进程模型

该服务以多个操作系统进程运行：

- **主进程**（`main.py`）：HTTP API（9001）、Qt 广播 TCP（9002）、内部中继 TCP（9003）、`ProcessManager`（启动/监控工作进程）。
- **推理工作进程**（`core/worker/inference_worker.py`）：每个启用的摄像头对应一个。每个工作进程拥有自己的 RTSP 解码器、推理模型（仅针对分配给它的算法）、`ByteTracker`、`EventEngine` 和 `AlarmManager`。

工作进程连接到 9003 端口的中继，并发送以换行分隔的 JSON 消息（格式与 9002 端口相同）。主进程将这些消息原样转发给 Qt 客户端。

### 启动顺序（`main.py`）

1. 加载 `config/config.yaml`，初始化日志
2. 在 9002 端口启动 `TCPServer`（Qt 客户端广播）
3. 初始化 SQLite 数据库（`data/cameras.db`）
4. 启动 `CameraManager`（从数据库加载摄像头列表，不启动解码器）
5. 在 9003 端口启动 `InternalTCPRelay`（必须在工作进程连接之前就绪）
6. 创建 `ProcessManager`；将其与 `CameraManager` 关联
7. 启动 uvicorn（FastAPI，9001 端口）
8. `ProcessManager.start_all()` — 启动 N 个工作进程（每个启用的 `IpcInfo` 行对应一个）

### 逐帧处理（在每个 `InferenceWorker` 内部）

```
VideoDecoder.get_latest_frame()
  → MultiModelInferenceManager.infer_for_algorithms(frame, camera's algo_ids)
      [ThreadPoolExecutor — 仅加载该摄像头的模型]
  → ByteTracker.update(detections, frame)
  → 发送 DetectionResult JSON → 9003 端口 → 主进程 → 9002 端口 → Qt 客户端
  → EventEngine.process_detections(...)   # 滑动窗口抑制
  → AlarmManager.create_alarm(...)        # 冷却、截图、数据库持久化
  → 发送 AlarmEvent JSON → 9003 端口 → 主进程 → 9002 端口 → Qt 客户端
```

摄像头状态由每个工作进程每 5 秒通过 9003 端口广播一次。

### 动态摄像头管理（API 驱动）

`CameraManager` 的 CRUD 方法会传播到 `ProcessManager`：
- `add_camera()` → 如果启用则 `spawn_worker(ipc_id)`
- `update_camera()` → 如果启用则 `restart_worker(ipc_id)`（任何配置变更）；如果禁用则 `stop_worker(ipc_id)`
- `remove_camera()` → `stop_worker(ipc_id)` + 数据库删除

意外死亡的工作进程由 `ProcessManager._monitor_loop()` 每 10 秒重启一次。

### 关键新文件

| 文件 | 作用 |
|---|---|
| `core/worker/inference_worker.py` | 子进程类 + `run_inference_worker` 入口点 |
| `core/process_manager.py` | 启动/监控/重启工作进程 |
| `core/tcp/internal_relay.py` | `InternalTCPRelay` — 9003 端口监听器，转发到 `TCPServer` |

### 配置

`config/config.yaml` 控制运行时行为。关键部分：

- `tcp.port` / `tcp.internal_port`（9003）/ `tcp.internal_connect_host`（127.0.0.1）
- `decoder.backend`：`opencv`（每个工作进程一个 `VideoDecoder`）或 `sophon`（每个工作进程一个 `SophonVideoDecoder`，需要安装了 SAIL SDK 的 BM1688 硬件）
- `inference.backend`：`pytorch` 或 `sophon`；`inference.device`：`cpu` 或 `cuda`
- `inference.imgsz`：模型输入尺寸（默认 `320`）
- `inference.inference_timeout`：单模型超时时间，单位毫秒（默认 `80.0`）
- `api.port` / `api.workers`（必须为 1 — 更多 worker 会 fork ProcessManager）

算法级配置（置信度、标签映射、冷却时间、窗口/阈值）位于 `algorithms` SQLite 表中。修改后需要通过更新摄像头 API 重启受影响的工作进程（或完整重启服务）。

### 添加新的检测模型

1. 将 `.pt` 文件放入 `models/pt/`
2. 向 `algorithms` 表插入一行，包含 `model_path`、`confidence_threshold`、`label_map`（JSON）、`alarm_type`、`alarm_window`、`alarm_threshold`、`alarm_cooldown`
3. 通过 `PUT /api/v1/ipc/{id}` 将算法分配给摄像头（`algorithm_ids` 字段，逗号分隔的 ID）
4. 该摄像头的工作进程会自动重启并加载新模型

### 内部消息协议（9003 端口）

工作进程复用 `DetectionResult.to_dict()`、`AlarmEvent.to_dict()` 和 `CameraStatus.to_dict()` — 与 Qt 客户端在 9002 端口收到的内容完全相同。中继只是逐行转发，不做解析逻辑。

### 数据库

SQLite 位于 `data/cameras.db`，包含四张表：`IpcInfo`、`algorithms`、`alarm_events`、`alarm_scene`。启动时自动迁移 schema。每个进程（主进程 + 每个工作进程）持有自己的 SQLAlchemy 连接池。摄像头 RTSP 凭据使用 `.env` 中的 `CAMERA_ENCRYPTION_KEY` 通过 Fernet 加密。