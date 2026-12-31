# PyVarTracker 开发计划与进度

**当前进度**　阶段 3 已在 Windows、Python 3.10.11 下通过全量 pytest，120 项全部通过，语句与分支覆盖率均为 100%。阶段 4 的交互式 CLI 查看器实现已编写，尚未按项目约定在本地调试或测试。来源状态暂不纳入本阶段。手动验收以及持续写入、实时读取、晚启动验证按要求暂缓。

新会话先读本文件及 [AGENTS.md](AGENTS.md) 中的注释、docstring 和工程约定，再按需查阅 [DESIGN.md](DESIGN.md) 中的已确认语义和待定项。
每次推进阶段时同步更新当前进度、实现入口、验证结果和下一步。

## 阶段计划

| 阶段 | 状态 | 交付内容 |
| --- | --- | --- |
| 0 工程初始化 | 测试配置已验证，安装与构建待验证 | Python 3.7+、src 布局、setuptools、pytest，核心仅用标准库，行宽 120 |
| 1 基础快照 | 阶段 1 全量测试通过 | 内置类型快照、可配置限制、循环检测、未知类型、诊断及独立编码 |
| 2 本机共享存储 | Windows 全量测试通过，手动验收暂缓 | 工作区、SQLite WAL、来源实例与接管、心跳、事务更新与只读查询 |
| 3 跟踪接口与运行时 | Windows 全量测试通过 | configure、track_value、track_values、tracker、remove、全局禁用、进程隔离、有界队列、后台写入、flush 和 diagnostics |
| 4 CLI 查看 | 实现已编写，验证待进行 | 交互式来源和分类选择、变量列表、值查看、周期刷新，完成双进程上报与 CLI 查看。来源状态暂不纳入 |
| 5 HTML 查看 | 待开发 | 按需启动的查看器、结构与值分开读取、实时开关、手动刷新与失联显示 |
| 6 验证与发布 | 待开发 | Windows/Linux、Python 版本及环境兼容性、长期运行与开销测量、安装与发布验证 |

第一版还需增量接入 NumPy 标量和数组、pandas Series 和 DataFrame。适配时保留形状、类型、行列索引和截断信息，覆盖对象元素的独立快照。自定义类型自动解析和历史曲线留待后续讨论。

## 已实现的内部接口

- [pyproject.toml](pyproject.toml) 定义包、开发依赖和 Ruff 行宽。[.editorconfig](.editorconfig) 设置 Python 的 120 列行宽。
- [SnapshotLimits](src/vartrc/config.py) 按顶层变量配置限制。原型默认每个容器 2048 项、深度 16、总节点 20000 个、编码上限 4 MiB。
  字符串上限为 16384 个字符，字节串上限为 16384 字节。后续根据实测调整。
- [Snapshotter.capture](src/vartrc/core/snapshot.py) 同步采集单个值，返回不可变的 [Snapshot](src/vartrc/core/models.py)。
  支持 None、bool、int、float、str、bytes、dict、list、tuple、set、frozenset。
  按确切类型选择适配器，未知对象记录类型名，循环引用只终止当前分支。字典保留有类型的键值对。
- 采集失败返回 None，业务值 None 则产生类型为 NoneType 的节点。严格模式会重新抛出采集异常。
  `diagnostics()` 返回当前采集器的累计计数，包括截断原因、循环、未知类型和失败次数。
- `Snapshotter.encode` 供后续写入线程调用。[编码器](src/vartrc/core/codec.py) 生成版本 1 的 JSON 字节串。
  整数、浮点数、字节串分别使用 `hex`、`float.hex`、`bytes.hex` 表示。编码超限或失败时记录诊断并返回 None。

- [database_path](src/vartrc/workspace.py) 解析用户默认目录或显式目录下的 `state.sqlite3`。各平台路径与共享权限见 [DESIGN.md 第 3.1 节](DESIGN.md#31-层级)。
- [open_writer](src/vartrc/storage.py) 按需建库，`claim` 注册来源并清空前一实例的变量。`publish` 先编码整批快照，再在同一事务内检查所有权与版本、更新提到的变量并校验配额。`remove` 显式移除，`heartbeat` 单独更新活跃时间。时间戳使用 Unix 纳秒。
- `open_reader` 以只读连接打开已有工作区。每次刷新使用一个短上下文，`sources`、`categories`、`variables` 从首次查询起共用一致视图。变量默认只读根节点元数据，`include_values=True` 同时读取编码文档。
- [StorageLimits](src/vartrc/config.py) 原型默认每分类 2048 个变量、32 MiB，每来源 8192 个变量、128 MiB，工作区共 256 个来源、512 MiB。每个变量计入编码文档及 UTF-8 分类和变量名，工作区另计来源名、主机名和实例标识。SQLite 页、索引和 WAL 的实际磁盘占用另行测量。各写入端应采用一致的配额。

## 阶段 3 跟踪接口与运行时

- [公开接口](src/vartrc/__init__.py) 包含 `configure`、`track_value`、`track_values`、`remove`、`tracker`、`flush` 和 `diagnostics`。调用示例和原型约定见 [DESIGN.md 第 2 节](DESIGN.md#2-已确认的跟踪语义)。
- [运行时](src/vartrc/runtime.py) 在调用线程采集快照，按来源分配版本，整批入队。每进程按需启动一个后台线程，负责来源注册、编码、事务提交、独立心跳和重连。进程退出时限时等待队列处理，fork 后仅沿用设置。
- 默认队列容量 256 批，含正在写入的批次。按入队顺序处理，队首暂时失败时保留原版本、快照和时间重试。队列满时拒绝新操作并计数。诊断项及配置行为见 [DESIGN.md 第 2.6 节](DESIGN.md#26-全局开关与异常处理)。

## 下一步

阶段 4 通过只读存储接口实现交互式 CLI 来源、分类、变量和值查看。入口为 `vartrc` 或 `python -m vartrc`，`--workspace` 指定工作区，`--refresh` 启用初始周期刷新。界面支持方向键或 `j`/`k` 选择、回车进入、`b` 返回、`r` 刷新、空格切换自动刷新和 `q` 退出。来源状态、`host` 和内部 `version` 不在默认界面展示。CLI 进入备用屏幕，退出时恢复进入前的终端内容。Unix 使用 ANSI 备用屏幕，Windows 优先使用 ANSI 备用屏幕，不可用时使用原生控制台缓冲区。实现与跨平台终端行为尚未在本地调试或测试。

## 验证记录

- [需求与测试对应表](TEST_MATRIX.md) 按设计条款列出阶段 1 至 3 的用例与后续验收项。开发依赖包含 pytest-cov 和 Hypothesis。

### 持续集成（已编写，待首次运行）

- [GitHub Actions](.github/workflows/ci.yml) 在目标为 master 的 PR、推送到 master 或手动触发时安装 .[dev] 并执行全量 pytest。[环境矩阵](TEST_MATRIX.md#持续集成环境) 覆盖 17 个 GitHub 托管运行器组合，并在 CentOS 6/7 兼容容器中遍历镜像提供的全部 CPython 3.7+ 解释器，汇总检查 CI 要求全部通过。
- Windows 和 Ubuntu x64 的 Python 3.10 使用阶段 3 的全包覆盖率命令，语句和分支目标均为 100%。各环境的依赖安装、测试结果和两项覆盖率实测待 GitHub 首次运行后记录。

### 阶段 3 验证结果

- Windows（10.0.26300、AMD64）、Python 3.10.11、SQLite 3.40.1、pytest 9.2.0、pytest-cov 7.1.0、coverage 7.16.2、Hypothesis 6.168.5。
- 在仓库根目录执行 `.\.venv\Scripts\python.exe -m pytest -q --cov=src/vartrc --cov-branch --cov-report=term-missing --cov-fail-under=100`。120 项全部通过，耗时 5.96 秒。整个 `src/vartrc` 包语句覆盖 655/655、分支覆盖 194/194，均为 100%。
- [运行时测试](tests/test_runtime.py) 验证了配置与禁用、绑定对象、同步及后台异常、线程时序、队列边界、恢复重试、来源接管和退出处理。当前系统实际支持并验证了 `spawn`，另通过模拟回调验证了 fork 后的状态重建。真实 `fork` 和 `forkserver` 待在支持这些启动方式的平台上验证。

### 阶段 2 验证结果

- 用户提供的 Windows（win32）、Python 3.10.11 全量报告显示 89 项通过，耗时 6.14 秒。整个 `src/vartrc` 包语句覆盖 375/375、分支覆盖 108/108，均为 100%。报告未列出原始命令及 SQLite 版本，复测命令见 [TEST_MATRIX.md](TEST_MATRIX.md)。
- [存储测试](tests/test_storage.py) 已覆盖独立连接同时建库、子进程接管、读事务期间提交、故障注入与配额边界。[手动验收脚本](tests/check_workspace.py) 暂缓，步骤与通过条件保留在[测试对应表](TEST_MATRIX.md#阶段-2-手动集成验收)。

### 阶段 1 既有结果

- Windows、Python 3.10.11、pytest 9.2.0、pytest-cov 7.1.0、coverage 7.16.2、Hypothesis 6.168.5。50 项固定用例分支覆盖率达到 100%。
- 全量执行 `python -m pytest -q --cov=src/vartrc --cov-branch --cov-report=term-missing --cov-fail-under=100 --hypothesis-show-statistics`。57 项全部通过，其中 7 项[性质测试](tests/test_snapshot_properties.py)各通过 100 个有效样例。整个 `src/vartrc` 包语句覆盖 165/165、分支覆盖 50/50，均为 100%。

### 后续集成验收

- 项目约定为用户明确要求后再进行本地调试、测试和构建。Linux、Python 3.7 和其他版本的兼容性、安装与构建待验证。
- 暂缓跨账号权限等手动验证，以及两个入口进程按 100 ms 或更长间隔持续上报、实时读取、查看器晚启动和相关开销测量。
