# PyVarTracker 开发计划与进度

**当前进度**　阶段 2 已在 Windows、Python 3.10.11 下通过全量 pytest，89 项通过，语句与分支覆盖率均为 100%。跨账号共享、持续多进程读写和其他平台的集成验收待执行。

新会话先读本文件及 [AGENTS.md](AGENTS.md) 中的注释、docstring 和工程约定，再按需查阅 [DESIGN.md](DESIGN.md) 中的已确认语义和待定项。
每次推进阶段时同步更新当前进度、实现入口、验证结果和下一步。

## 阶段计划

| 阶段 | 状态 | 交付内容 |
| --- | --- | --- |
| 0 工程初始化 | 测试配置已验证，安装与构建待验证 | Python 3.7+、src 布局、setuptools、pytest，核心仅用标准库，行宽 120 |
| 1 基础快照 | 阶段 1 全量测试通过 | 内置类型快照、可配置限制、循环检测、未知类型、诊断及独立编码 |
| 2 本机共享存储 | Windows 全量测试通过，集成验收待执行 | 工作区、SQLite WAL、来源实例与接管、心跳、事务更新与只读查询 |
| 3 跟踪接口与运行时 | 待开发 | configure、track_value、track_values、tracker、显式移除、全局禁用、进程隔离、有界队列和后台写入 |
| 4 CLI 查看 | 待开发 | 来源和分类选择、变量列表、值与状态、周期刷新，完成双进程上报与 CLI 查看 |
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

## 阶段 3 接手点

1. 接入 `configure`、显式上报、绑定对象、移除和全局禁用。工作区参数表示目录。每个进程独立初始化，写入线程持有连接，每个来源启动时只调用一次 `claim`。重连复用原实例，遇到 `StaleInstance` 停止该来源的写入及心跳。
2. 在接受批次时按来源分配严格递增的版本，更新和移除共用序列。先按来源顺序处理有界队列，暂时性存储故障用同一版本、采集时间和快照重试，避免后续版本先提交。`StaleVersion` 表示版本无效或已经提交了相同或更高版本。
3. 编码失败和 `StorageFull` 等拒绝需要整批记录诊断。若合并，只有旧批次的全部操作都被后续操作覆盖时才能整体省略，须验证恢复后最后接受的值最终可见。心跳间隔、失联超时及公开接口返回值仍待定。

## 验证记录

- [需求与测试对应表](TEST_MATRIX.md) 按设计条款列出阶段 1、2 的用例与后续验收项。开发依赖包含 pytest-cov 和 Hypothesis。

### 阶段 2 验证结果

- 用户提供的 Windows（win32）、Python 3.10.11 全量报告显示 89 项通过，耗时 6.14 秒。整个 `src/vartrc` 包语句覆盖 375/375、分支覆盖 108/108，均为 100%。报告未列出原始命令及 SQLite 版本，复测命令见 [TEST_MATRIX.md](TEST_MATRIX.md)。
- [存储测试](tests/test_storage.py) 已覆盖独立连接同时建库、子进程接管、读事务期间提交、故障注入与配额边界。[持续读写和跨账号验收](tests/check_workspace.py) 需单独启动，尚待执行，步骤与通过条件见[测试对应表](TEST_MATRIX.md#阶段-2-手动集成验收)。
- Windows、Linux 真实用户及服务账号共享目录、WAL 和 SHM 权限待实测。macOS 当前仅提供默认路径规则，待验证。

### 阶段 1 既有结果

- Windows、Python 3.10.11、pytest 9.2.0、pytest-cov 7.1.0、coverage 7.16.2、Hypothesis 6.168.5。50 项固定用例分支覆盖率达到 100%。
- 全量执行 `python -m pytest -q --cov=src/vartrc --cov-branch --cov-report=term-missing --cov-fail-under=100 --hypothesis-show-statistics`。57 项全部通过，其中 7 项[性质测试](tests/test_snapshot_properties.py)各通过 100 个有效样例。整个 `src/vartrc` 包语句覆盖 165/165、分支覆盖 50/50，均为 100%。

### 后续集成验收

- 项目约定为用户明确要求后再进行本地调试、测试和构建。Linux、Python 3.7 和其他版本的兼容性、安装与构建待验证。
- 集成验收使用两个入口进程、约 1000 元素的字典、数组和表格，按 100 ms 或更长的间隔上报。检查同名覆盖、批量可见性、最终值、来源接管、失联及查看器晚启动。记录调用耗时、内存、写入量和查看延迟。
