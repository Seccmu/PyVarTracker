# PyVarTracker 需求与测试对应表

条款来自 [DESIGN.md](DESIGN.md)。下表列出阶段 1 至 3 的可观察行为和 pytest 函数名，同一函数的参数组合共用一行。
具体预算单位、诊断键和 JSON 版本遵循[当前内部接口](PLAN.md#已实现的内部接口)。运行环境和实测结果见[验证记录](PLAN.md#验证记录)。

在已安装 `.[dev]` 的项目环境中，从仓库根目录运行全量验收。核对所有收集到的用例均通过，并检查语句和分支缺口。

```shell
python -m pytest -q --cov=src/vartrc --cov-branch --cov-report=term-missing --cov-fail-under=100
```

## 持续集成环境

[CI 工作流](.github/workflows/ci.yml) 在以下环境安装项目和开发依赖，执行本表中阶段 1 至 3 的全量 pytest。各组合待首次运行验证。Windows 和 Ubuntu x64 的 Python 3.10 另执行上方命令中的覆盖率检查。CentOS 6/7 兼容任务会遍历镜像内所有可执行的 CPython 3.7+ 解释器，不把旧镜像能否提供某个未来版本写死在工作流里。

| 环境 | CPython | 重点验证 |
| --- | --- | --- |
| Ubuntu 22.04 x64 | 3.7、3.8、3.9 | §9 最低版本及旧版依赖安装 |
| Ubuntu 24.04 x64 | 3.10 至 3.15、3.14t | §3.3 子进程隔离及退出提交，含平台提供的 `fork` 和 `forkserver` |
| Windows Server 2025 x64 | 3.7、3.10、3.14、3.14t、3.15 | §3.1、§3.3、§5 路径、`spawn` 和 SQLite WAL |
| Ubuntu 24.04 ARM64 | 3.14t、3.15 | §3.2、§6.3 原生 ARM64 上的并发与队列行为 |
| manylinux2010 x64（CentOS 6，glibc 2.12） | 镜像内全部 CPython 3.7+ | §5、§9 旧版系统库下的安装和读写 |
| manylinux2014 x64（CentOS 7，glibc 2.17） | 镜像内全部 CPython 3.7+ | §5、§9 旧版系统库下的安装和读写 |

3.14t 设置 `PYTHON_GIL=0` 并检查 `sys._is_gil_enabled()` 返回假。两个容器共用 Ubuntu 宿主内核，记录镜像中 Python 实际链接的 SQLite 版本。生产机的内核、Python 与 SQLite 组合仍待现场验证，尤其是只读连接打开 WAL 数据库的行为（`test_readers_only_open_existing_wal_databases`）。

## 配置和预算 · [test_limits.py](tests/test_limits.py)

| 设计条款 | 验收行为 | 测试函数 |
| --- | --- | --- |
| §2.6、§6.2 | 五种限制逐项拒绝负数、浮点数和布尔值，错误指出字段 | `test_limits_reject_invalid_numbers` |
| §6.2 | 除深度外各限制拒绝 0、接受 1 | `test_positive_limits_reject_zero_and_accept_one` |
| §2.6 | 创建采集器时立即拒绝非法配置对象和非布尔严格开关 | `test_snapshotter_rejects_invalid_options_before_capture` |
| §6.2 | 深度为 0 时仅截断非空容器，标量和空容器完整保留 | `test_zero_depth_truncates_only_nonempty_containers` |
| §6.2 | 容器独立计数，字典按键值对计项，越界才截断 | `test_item_limit_counts_dictionary_pairs_per_container` |
| §6.2 | 节点预算为 1 时保留根节点，区分空容器和截断 | `test_one_node_keeps_only_the_root` |
| §6.2 | 单项字典有 2、3、4 个节点预算时均只输出完整键值对 | `test_node_limit_requires_room_for_both_key_and_value` |
| §6.1、§6.2 | 字符串按码点、字节串按字节截断，保留原长和原因 | `test_string_limit_counts_code_points_or_raw_bytes` |
| §2.6、§6.2 | 兄弟节点共用字节预算，整数超限后下一次采集预算恢复 | `test_capture_shares_the_byte_budget_across_siblings_and_resets_after_failure` |

## 快照、并发和诊断 · [test_snapshot.py](tests/test_snapshot.py)

| 设计条款 | 验收行为 | 测试函数 |
| --- | --- | --- |
| §2.1、§6.1 | 原对象清空后共享子节点仍完整，仅回到祖先的引用标记为循环 | `test_capture_preserves_shared_children_when_they_reference_an_ancestor` |
| §2.1、§6.1 | 非空集合和冻结集合保留类型、成员，源集合修改不影响快照 | `test_capture_detaches_nonempty_sets_without_assuming_iteration_order` |
| §6.1 | 未知子类只显示类型名，跳过实例及元类的自定义钩子 | `test_capture_skips_user_hooks_for_unsupported_list_subclasses` |
| §6.2 | 复合键耗尽预算时仍为对应值保留节点 | `test_capture_preserves_the_value_when_a_tuple_key_is_truncated` |
| §6.2 | 嵌套限制分别计数，下一次采集恢复预算 | `test_capture_resets_budgets_after_nested_truncation` |
| §6.1、§6.3 | 编码区分同形异类键，保留大整数、特殊浮点和字节串 | `test_encoding_preserves_key_types_when_keys_look_alike_as_strings` |
| §6.2、§6.3 | Unicode 转义后仍超限时，分别记录采集截断和编码失败 | `test_encoding_rejects_the_snapshot_when_unicode_escapes_exceed_the_byte_limit` |
| §2.6、§6.2 | 超大整数采集失败与业务值 None 可区分，严格模式抛出原异常 | `test_capture_rejects_oversized_integers_but_accepts_none` |
| §2.6、§3.2 | 遍历中改变列表长度，两种模式均记录失败且能继续采集 | `test_capture_handles_a_list_size_change_during_traversal` |
| §3.2、§6.2 | 四线程重叠访问共享子列表时隔离路径和预算，累计每次截断 | `test_concurrent_captures_isolate_budgets_and_accumulate_diagnostics` |
| §2.6、§6.3 | 读取诊断得到独立副本，计数按实例累计 | `test_diagnostics_return_independent_copies_of_cumulative_counts` |

## 编码和典型负载 · [test_codec.py](tests/test_codec.py)

| 设计条款 | 验收行为 | 测试函数 |
| --- | --- | --- |
| §6.1、§6.2 | 成功编码后父子节点各保留原长和截断原因，布尔值保持 JSON 布尔类型 | `test_encoding_preserves_nested_truncation_and_original_sizes` |
| §6.2 | 文档上限恰好等于实际字节数或多 1 字节时成功，少 1 字节时拒绝 | `test_encoding_accepts_the_exact_document_size_and_rejects_one_byte_less` |
| §2.6、§6.3 | 严格模式下编码超限记录诊断，后续正常文档仍可编码 | `test_strict_mode_records_oversized_documents_and_recovers` |
| §2.6、§6.3 | 非法根节点触发类型错误，写入侧两种模式均只计编码失败 | `test_encoding_reports_invalid_roots_without_charging_the_byte_limit` |
| §1、§6.2 | 默认限制下逐项核对 1000 个字典条目的编码结果 | `test_default_limits_preserve_a_thousand_dictionary_entries` |

## Hypothesis 性质测试 · [test_snapshot_properties.py](tests/test_snapshot_properties.py)

全量 pytest 自动收集以下用例。单独运行 `python -m pytest -q tests/test_snapshot_properties.py --hypothesis-show-statistics` 可查看每项性质的有效样例数、生成重试和失败情况。

| 设计条款 | 验收行为 | 测试函数 |
| --- | --- | --- |
| §2.1、§6.1 | 共享子列表和外层字典清空后，已采集快照的编码仍与修改前一致 | `test_snapshot_keeps_its_encoding_after_shared_inputs_change` |
| §6.2 | 在嵌套结构中同时限制节点数、深度和每个容器的项数，逐节点核对截断标记与累计诊断 | `test_nested_captures_obey_all_container_limits_and_report_each_truncation` |
| §6.1、§6.2 | 不同长度的元组键即使被截断，也保留其匹配的值和完整键值对 | `test_compound_keys_keep_their_matching_values_under_node_pressure` |
| §6.1、§6.2 | 任意文本和字节串保留允许的最长前缀、原长和截断状态 | `test_text_and_bytes_keep_the_longest_allowed_prefix` |
| §6.2、§6.3 | 同一快照在随机字节上限及实际文档长度临界值附近，要么完整编码，要么记录超限失败 | `test_encoding_succeeds_exactly_when_the_complete_document_fits` |
| §6.2、§6.3 | 节点预算耗尽后重复采集有序输入，编码与新采集器一致 | `test_repeated_captures_match_a_fresh_reader_after_truncation` |
| §2.6、§6.2 | 字节耗尽后再采集整数触发失败，下一次采集可使用全部字节预算 | `test_capture_restores_the_full_byte_budget_after_failure` |

## 阶段 2 工作区与存储 · [test_storage.py](tests/test_storage.py)

以下场景随 Windows、Python 3.10.11 全量 pytest 通过。路径分支模拟环境变量，跨账号权限及真实平台行为另做集成验收。

| 设计条款 | 验收行为 | 测试函数 |
| --- | --- | --- |
| §3.1、§5 | 按系统和账号选择目录，忽略无效环境路径，跨启动目录复用默认库，显式目录隔离同名来源 | `test_default_paths_follow_the_user_environment`、`test_default_workspace_follows_the_account_across_working_directories`、`test_explicit_directories_isolate_identical_sources` |
| §3.1、§5 | 拒绝空路径和网络共享，查看器不创建缺失的库，WAL 生效，晚启动可读且禁止写入 | `test_invalid_workspaces_are_rejected`、`test_readers_only_open_existing_wal_databases` |
| §2.6、§5、§6.2 | 写入配置和 WAL 初始化失败可见，仅短暂锁冲突重试，同时建库和争用最后一个来源名额时只允许一个提交 | `test_writer_rejects_invalid_configuration_and_unavailable_wal`、`test_wal_initialization_retries_only_temporary_contention`、`test_concurrent_writers_share_the_last_source_slot` |
| §2.2–2.4、§5 | 名称保持原样，更新共享时间与版本，完整替换、保留未提及项、显式移除，结构可单读 | `test_batches_replace_only_named_values_and_preserve_literal_names`、`test_invalid_names_leave_the_previous_batch_intact` |
| §3.3、§5 | 独立心跳、主机和进程信息，子进程接管清空所有分类，旧写入、移除和心跳失效 | `test_heartbeats_are_independent_of_variable_updates`、`test_a_new_process_takes_over_only_its_source` |
| §2.2、§2.4、§6.3 | 多次查询共用一致视图，过期批次和移除不能覆盖新状态，编码或数据库中途失败整批回滚、可重试 | `test_a_reader_sees_one_generation_during_a_concurrent_commit`、`test_versions_prevent_replayed_updates_and_removals`、`test_failed_batches_preserve_values_and_allow_retry` |
| §2.6、§6.2 | 配置错误可见，分类、来源和工作区在边界内可写，超限回滚，移除后释放容量 | `test_storage_limits_require_positive_integers`、`test_variable_limits_apply_to_the_final_state`、`test_workspace_limits_include_sources_and_release_replaced_values` |

## 阶段 3 跟踪与运行时 · [test_runtime.py](tests/test_runtime.py)

以下场景已随 Windows、Python 3.10.11 全量 pytest 通过，使用同步事件和可控故障固定时序。子进程实测使用 `spawn`，fork 重置回调通过模拟验证。详见[阶段 3 验证结果](PLAN.md#阶段-3-验证结果)。

| 设计条款 | 验收行为 | 测试函数 |
| --- | --- | --- |
| §2.1–2.5 | 调用时复制，字典变量与批次区分，顶层和绑定对象共享版本、覆盖和移除 | `test_bound_and_top_level_calls_share_one_source` |
| §2.2、§3.1 | 省略配置时使用用户默认工作区，配置切换时已接收批次保留原目录，采集中发生变更时拒绝提交 | `test_tracking_uses_the_default_workspace_without_configuration`、`test_workspace_changes_do_not_redirect_accepted_batches` |
| §2.6、§3.1 | 配置错误立即抛出，环境变量及显式禁用跳过采集和线程启动，可恢复启用 | `test_invalid_configuration_preserves_previous_options`、`test_disabled_tracking_skips_capture_and_storage` |
| §2.2、§2.6 | 非法名称、空批次和同步采集失败整批拒绝，严格模式传播异常 | `test_invalid_calls_follow_the_error_mode`、`test_capture_failure_rejects_the_whole_batch` |
| §3.2、§6.2–6.3 | 并发按接受顺序分配版本，调用线程采集，后台编码，队列满时整批拒绝 | `test_concurrent_calls_follow_acceptance_order`、`test_queue_capacity_includes_the_inflight_batch` |
| §3.3、§5 | 独立心跳，接管后停止旧来源，失效批次与已排队移除均不能夺回所有权 | `test_heartbeat_retires_only_the_displaced_source`、`test_takeover_rejects_inflight_and_queued_operations` |
| §3.3、§6.3 | fork 重建锁和队列，按平台支持的启动方式验证子进程隔离和退出提交，退出时中止故障重试 | `test_fork_hook_preserves_settings_and_replaces_runtime_state`、`test_child_runtime_is_independent_of_the_parent`、`test_shutdown_finishes_pending_work_without_unbounded_retries` |
| §2.6、§6.3 | 重试保持版本和所有权，永久错误可诊断，后续可恢复 | `test_transient_failures_retry_the_same_batch_in_order`、`test_background_rejections_are_observable_and_recoverable` |
| §2.4、§3.3 | 写入端能报告重复版本，随后用原实例提交新版本 | `test_writer_reports_an_already_committed_version_without_reclaiming` |

## 阶段 2 手动集成验收

**暂缓**　跨账号等手动场景、持续写入、实时读取和晚启动验证均已搁置。以下步骤留待恢复验收时使用。

[check_workspace.py](tests/check_workspace.py) 通过阶段 2 存储接口检查 §2.2、§3.1、§5、§6.3。每轮使用新的本机测试目录，写入端会接管 `probe-A` 或 `probe-B`。各终端使用同一版本的项目，在仓库根目录运行，确保当前 Python 环境可导入 `vartrc`（可安装 `python -m pip install -e ".[dev]"`）。手动脚本独立于 pytest，以下场景待执行。

### 持续并发和晚启动

先用同一账号和三个独立终端。Windows 示例路径为 `C:\Users\Public\vartrc-check\run01`，Linux 可替换为当前账号可写的本机绝对路径。前两条命令分别在终端 1、2 启动。看到两个 `Claimed` 后立即在终端 3 启动 `live`。三个进程全部退出后再运行 `verify`。

```shell
python tests/check_workspace.py write C:\Users\Public\vartrc-check\run01 A
python tests/check_workspace.py write C:\Users\Public\vartrc-check\run01 B
python tests/check_workspace.py live C:\Users\Public\vartrc-check\run01 A B
python tests/check_workspace.py verify C:\Users\Public\vartrc-check\run01 A B
```

- 两个写入端各提交 600 批，每批含计数器和 1000 项字典，间隔至少 100 ms，每 10 批更新一次心跳。两个写入端均需正常退出。
- `live` 需在两个来源同时活动时观察到各自版本推进，每次读到的两个变量必须版本和采集时间一致，计数器、所有键值、来源和实例均匹配。允许跳过中间版本。120 秒为脚本等待上限，超时需结合最后版本与写入端日志排查。
- `live` 和 `verify` 都应打印 `PASS`，两个最终版本均为 600。另用新目录交换启动顺序，确保两个账号分别作为首个建库者时都能通过。

### 跨账号和权限

用 `whoami` 核对实际身份。Windows 在新建的本机 NTFS 测试目录为两个写入账号授予可继承的“修改”权限，使用 `icacls` 查看目录和文件权限。Linux 使用本机目录、共享组、目录 setgid 和默认 ACL，或配合允许组写的 umask。用 `id` 和 `getfacl` 核对目录、主库、WAL 和 SHM 的实际权限。服务部署另用实际服务身份复测。

| 场景 | 步骤 | 通过条件或应记录的行为 |
| --- | --- | --- |
| 共同写入 | 两账号各运行一个 `write`，任一账号执行 `live` 和 `verify` | 两来源均推进到 600，重开可读，互换建库账号后结果一致 |
| 文件系统只读 | 账号 A 运行 `write <目录> A`，只读账号 B 在 A 活动期间运行 `live <目录> A`，全部退出后再运行 `verify <目录> A` | 活动期能读取完整批次。记录退出后辅助文件是否存在以及冷读结果。若辅助文件缺失且目录禁止创建，SQLite 可能拒绝冷读，需单独记录为部署限制 |
| 拒绝访问 | 对已有数据且无访问权限的第三个普通账号运行 `verify <目录> A B`，再用授权账号复查 | 未授权账号打开或查询失败，授权账号仍可读到原最终值 |

### 平台与版本

在真实 Windows、Linux 或对应虚拟机上分别验证 Python 3.7、3.10 和一个当前受支持的新版本。每个组合使用独立环境，记录系统版本、Python、`sqlite3.sqlite_version`、安装结果、全量 pytest 结果和以上手动输出。先用文件开头的命令执行全量测试，再做持续并发与晚启动验收。至少在两种系统上各完成一次跨账号验收。Python 3.7 若遇开发依赖安装问题，分开记录核心包安装、手动脚本与测试依赖结果。macOS 另验默认路径。

## 阶段 4 交互式 CLI 查看器

实现入口为 [cli.py](src/vartrc/cli.py)，命令入口为 `vartrc` 和 `python -m vartrc`。以下用例尚未编写和执行，待按项目约定进行本地验证后补入测试表上方。

| 设计条款 | 待验证行为 | 计划用例 |
| --- | --- | --- |
| §4.1、§5 | 无参数进入交互界面，工作区参数传递到只读查看器，缺少工作区时显示可恢复错误 | 待补充 |
| §4.1、§5 | 来源、分类、变量和值可逐级选择，返回键回到上一级，值读取不修改工作区 | 待补充 |
| §4.1、§5 | `r` 手动刷新，空格切换周期刷新，`q` 退出并恢复终端状态 | 待补充 |
| §4.1、§5 | Windows 和 Unix 终端按键映射、Windows 屏幕缓冲区原地清屏及非交互终端错误提示 | 待补充 |
| §4.1、§5 | 默认界面不展示来源状态、`host` 和内部 `version` | 待补充 |

## 后续验收项

以下行为待相应阶段实现和验证。新增用例时将对应条款移入上方测试表，保留仍待验收的行为。

| 设计条款 | 待验证行为 | 计划阶段 |
| --- | --- | --- |
| §3.1、§5 | 真实系统账号、服务账号与共享目录继承权限，WAL、SHM 缺失或重建时的访问行为（暂缓） | 2、6 |
| §3.3 | 在支持 `fork` 和 `forkserver` 的平台运行 `test_child_runtime_is_independent_of_the_parent`，检查真实子进程隔离与退出提交 | 6 |
| §4、§5、§7 | CLI 和 HTML 晚启动、刷新、暂停、失联显示，查看器退出后采集继续 | 4、5 |
| §2.1、§6.1 | NumPy 和 pandas 的形状、类型、索引、截断及对象元素隔离 | 可选类型适配 |
| §1、§6.3、§9 | Windows/Linux、Python 3.7 和较新版本安装兼容性，双进程按 100 ms 及更长间隔持续上报和开销测量（持续场景暂缓） | 6 |
