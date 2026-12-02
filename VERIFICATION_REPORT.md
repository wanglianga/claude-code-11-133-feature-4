# 端到端场景验证报告

- 执行时间：2026-12-02 10:59:06 UTC
- 目标服务：`http://127.0.0.1:8000`
- 运行批次：`e317f20e`
- 结果：**66 通过 / 0 失败**

| # | 检查项 | 结果 | 细节 |
| --- | --- | --- | --- |
| 1 | 健康检查 /api/health | ✅ PASS | status=200 db=ok |
| 2 | 测试账号登录 ana | ✅ PASS | status=200 |
| 3 | 虚构账号 bo 可登录 | ✅ PASS |  |
| 4 | 虚构账号 chen 可登录 | ✅ PASS |  |
| 5 | 偏移表 Alpha 锚点段 (120:+60→+120, 300:+120→+60) | ✅ PASS | [(-720, 120, 60), (120, 300, 120), (300, 1058400, 60)] |
| 6 | 本地[180,240) 不存在：180/200 零解 | ✅ PASS | m180=0 m200=0 m240=[{'utc_min': 120, 'offset_min': 120, 'segment_index': 1, 'utc_label': '2026-01-01T02:00Z', 'local_label': '2026-01-01 04:00'}] |
| 7 | 本地[360,420) 重复：360/390 两解且为 utc 270(+120)/330(+60) | ✅ PASS | 390->[(270, 120), (330, 60)] |
| 8 | ana 账号种子数据齐备（16 个；全库 19 个含 bo/chen） | ✅ PASS | ana seed events=16 |
| 9 | 种子日切片数=13 | ✅ PASS | slices=13 |
| 10 | 种子日布局零遮挡（服务端校验） | ✅ PASS | [] |
| 11 | 种子日为单连通组且组宽=4（长会+早间峰值3） | ✅ PASS | groups=[(0, 4)] |
| 12 | 种子日异常带 gap[180,240]/fold[360,420] | ✅ PASS |  |
| 13 | 重复时刻双实例保存所选实际时刻 | ✅ PASS | A1=250-280 A2=310-340 L=0-1380 |
| 14 | 跨午夜会切两片且同 uid、UTC 在 1380 拼接 | ✅ PASS | slices=[('2026-01-01', 1350, 1380), ('2026-01-02', 1380, 1410)] |
| 15 | 切显示时区只改投影（ZB1 Alpha 05:00-06:00 / Beta 10:00-11:00，UTC 不变） | ✅ PASS | alpha=300-360 beta=600-660 |
| 16 | 拖动前布局零遮挡且单组宽3（长会+峰值2） | ✅ PASS | problems=[] groups=[(0, 3)] |
| 17 | 拖动移动成功且保留原 UTC 时长 | ✅ PASS | duration=60 conflicts=2 |
| 18 | 拖拽改结束：结束 UTC 更新且时长重新核正 | ✅ PASS | status=200 duration=105 |
| 19 | 拖动后布局零遮挡 | ✅ PASS | [] |
| 20 | 重排范围已记录且被拖片段落点正确 | ✅ PASS | changed_keys=['0fac3a95b7464f8dbccd879e90034bf0@2026-01-10'] 被拖片段新墙钟=630-735 |
| 21 | 拖动后同列无遮挡（逐列校验） | ✅ PASS | [] |
| 22 | 零解本地时间创建被拒绝(422) | ✅ PASS | status=422 |
| 23 | 两解未明确选择返回409并带候选 | ✅ PASS |  |
| 24 | 两解显式选择后保存实际时刻 | ✅ PASS | early=270 late=330 |
| 25 | 带 operation_id 创建成功且 revision=1 | ✅ PASS |  |
| 26 | 预期修订匹配时编辑成功(revision=2) | ✅ PASS |  |
| 27 | 旧修订标签保存冲突(409)且不覆盖 | ✅ PASS | stale_status=409 title=修订后标题 rev=2 |
| 28 | 同操作号重试回放同一结果 | ✅ PASS |  |
| 29 | 响应未知可按操作号查询 | ✅ PASS | query_status=200 |
| 30 | 同操作号不同载荷被拒绝(409) | ✅ PASS |  |
| 31 | 删除前桥接长会连接早晚密会（桥接组宽3），跨午夜片独立成组（共2组） | ✅ PASS | groups=[(0, 3, 5), (1, 1, 1)] |
| 32 | 删除桥接长会成功 | ✅ PASS |  |
| 33 | 删除后详情 404 | ✅ PASS |  |
| 34 | 删除后桥接断开、重新拆分为早晚等多个组且零遮挡 | ✅ PASS | groups_after=[(0, 2, 540, 620), (1, 2, 1140, 1220), (2, 1, 1410, 1440)] problems=[] |
| 35 | 删除后分片不再包含长会 | ✅ PASS |  |
| 36 | 详情/分片/服务端UTC记录一致（含跨午夜两片） | ✅ PASS | x_slices=2 |
| 37 | 临时日历清理（级联删除） | ✅ PASS |  |
| 38 | [订阅] 源模拟端可重置到初始 demo 源 | ✅ PASS | status=200 |
| 39 | [订阅] 源清单含 partner-acme（快照号/序号/保留位） | ✅ PASS | acme={'source_id': 'partner-acme', 'name': 'ACME 合作方共享日历', 'snapshot_id': 5, 'event_count': 5, 'latest_seq': 5, 'retained_from': 1} |
| 40 | [源端] 完整清单第 1 页有 next_page/has_more，无结束标记 | ✅ PASS | p1.has_more=True end=False |
| 41 | [源端] 末页有明确 end_of_list 与 listing_hash 全量指纹 | ✅ PASS | hash=eaacce0675 |
| 42 | [订阅] 创建订阅并初始完整同步（镜像 5 项） | ✅ PASS | status=201 |
| 43 | [订阅] 镜像键为源事件号（101..105），标记只读镜像 | ✅ PASS | nos=[101, 102, 103, 104, 105] |
| 44 | [订阅] 镜像进入日历网格（标记 is_mirror） | ✅ PASS | mirror_slices=6 |
| 45 | [订阅] 镜像只读：直接 PATCH 被拒（403） | ✅ PASS | status=403 |
| 46 | [源端] 源删除事件 102 | ✅ PASS |  |
| 47 | [订阅] 快照同步后源删除的会议从镜像消失、其余仍在 | ✅ PASS | stats={'created': 0, 'updated': 0, 'removed': 1, 'resurrected_skipped': 0, 'stale_skipped': 0, 'orphaned_notes': 0, 'notes_reattached': 0} |
| 48 | [订阅] 完整清单分页（大小2）全部页齐后不误删未翻到的后页 | ✅ PASS | pages=2 stats={'created': 0, 'updated': 0, 'removed': 0, 'resurrected_skipped': 0, 'stale_skipped': 0, 'orphaned_notes': 0, 'notes_reattached': 0} |
| 49 | [备注] 为源事件登记本地颜色与私密备注（attached） | ✅ PASS | status=attached |
| 50 | [备注] 网格切片带出本地颜色与私密备注标记 | ✅ PASS |  |
| 51 | [备注] 源删除后备注保留为失去来源（orphaned） | ✅ PASS | orphans=[(103, 'orphaned')] |
| 52 | [备注] 源事件号不复用：同名新事件不自动继承旧备注 | ✅ PASS |  |
| 53 | [源端] 删除后复用源事件号触发协议冲突（409） | ✅ PASS | status=409 |
| 54 | [订阅] 源身份不同+事件号相同：两条镜像互不相干 | ✅ PASS | uid_a=ecc4f9b8 uid_b=07c62a6e |
| 55 | [订阅] 重复订阅同源被拒（409） | ✅ PASS | status=409 |
| 56 | [千项] 订阅 1000 项源，镜像 1000 项 | ✅ PASS | mirror=1000 |
| 57 | [千项] 只改两项删一项：增量字节/访问远小于完整清单 | ✅ PASS | full=121365B/20req  inc=615B/1req |
| 58 | [千项] 强制游标过期 -> 安全重建（不再猜后续位置） | ✅ PASS | rebuilt=True |
| 59 | [千项] 重建后 999 项、改两项吸收新标题、删一项消失 | ✅ PASS | count=999 t777=BULK-777-EDITED |
| 60 | [取消] 取消订阅移除可见镜像日历、保留私密备注（转失去来源） | ✅ PASS | removed=4 cals 5->4 |
| 61 | [取消] 取消后旧代数后台批次被丢弃（409，不重新挂回） | ✅ PASS | status=409 |
| 62 | [取消] 取消后网格中不再有该源镜像（未重新挂回） | ✅ PASS | left=0 |
| 63 | [重建] 取消后重新激活订阅（备注按源号挂回） | ✅ PASS | status=200 |
| 64 | [重建] 强制完整重建成功 | ✅ PASS |  |
| 65 | [重建] 重建中取消：取消后该订阅无镜像残留（calendar_id 置空、无镜像事件） | ✅ PASS | active=False cal=None mirror=0 |
| 66 | [订阅] 端到端订阅场景全部执行完毕 | ✅ PASS |  |
