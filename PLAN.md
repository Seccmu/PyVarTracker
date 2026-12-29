# PyVarTracker 开发计划与进度

**当前进度**　阶段 0 的 pytest 配置和阶段 1 的基础快照已在 Windows、Python 3.10.11 下通过全量测试。下一步是阶段 2 的 SQLite 工作区与来源实例管理。

新会话先读本文件及 [AGENTS.md](AGENTS.md) 中的注释、docstring 和工程约定，再按需查阅 [DESIGN.md](DESIGN.md) 中的已确认语义和待定项。
每次推进阶段时同步更新当前进度、实现入口、验证结果和下一步。

## 阶段计划

| 阶段 | 状态 | 交付内容 |
| --- | --- | --- |
| 0 工程初始化 | 测试配置已验证，安装与构建待验证 | Python 3.7+、src 布局、setuptools、pytest，核心仅用标准库，行宽 120 |
| 1 基础快照 | 当前环境全量测试通过 | 内置类型快照、可配置限制、循环检测、未知类型、诊断及独立编码 |
| 2 本机共享存储 | 待开发 | 工作区、SQLite WAL、来源实例与接管、心跳、事务更新与只读查询 |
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

## 阶段 2 接手点

1. 确定默认工作区路径及显式共享目录的配置，兼顾跨用户访问 WAL、SHM 文件的权限。先实现本机 SQLite 存储接口。
2. 在事务内校验来源所属实例。新实例接管后从空状态开始，旧实例的更新、移除和心跳均应失效。
3. 按来源、分类、变量名保存最新值。整批编码成功后再事务提交，失败时保留整批旧值。未提到的变量继续保留。读取一批变量时使用一致的数据库视图。
4. 为后续运行时明确批次接受、重试和合并规则，保证数据恢复可写后最终值可见。分类、来源、队列和工作区的总量限制在存储及运行时阶段实现。

## 验证记录

- [需求与测试对应表](TEST_MATRIX.md) 按设计条款列出阶段 1 的用例与后续验收项。开发依赖包含 pytest-cov 和 Hypothesis。
- Windows、Python 3.10.11、pytest 9.2.0、pytest-cov 7.1.0、coverage 7.16.2、Hypothesis 6.168.5。50 项固定用例分支覆盖率达到 100%。
- 全量执行 `python -m pytest -q --cov=src/vartrc --cov-branch --cov-report=term-missing --cov-fail-under=100 --hypothesis-show-statistics`。57 项全部通过，其中 7 项[性质测试](tests/test_snapshot_properties.py)各通过 100 个有效样例。整个 `src/vartrc` 包语句覆盖 165/165、分支覆盖 50/50，均为 100%。
- 项目约定为用户明确要求后再进行本地调试、测试和构建。Linux、Python 3.7 和其他版本的兼容性、安装与构建待验证。
- 集成验收使用两个入口进程、约 1000 元素的字典、数组和表格，按 100 ms 或更长的间隔上报。检查同名覆盖、批量可见性、最终值、来源接管、失联及查看器晚启动。记录调用耗时、内存、写入量和查看延迟。
