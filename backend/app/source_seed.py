"""合作方源 demo 数据（幂等）。

在源模拟端 ``SOURCE`` 中准备两个命名空间，覆盖订阅镜像的关键场景：

* ``partner-acme``：合作方 ACME 的共享日历（题目主场景）。初始含多场会议
  （覆盖不同时间跨度与跨午夜），用于演示「源删除会议 -> 镜像消失」、
  「千项日历里只改两项删一项」的字节/访问比较（验证脚本会临时批量灌入
  1000 项）、「不可复用的事件号」协议冲突等。
* ``partner-orion``：另一个命名空间，事件号与 ACME 重叠（如 1、2），用来验证
  **源身份不同、事件号相同** 的两个源在镜像里互不相干。

幂等策略：若源已存在且已有事件则不重复写入；``--reset`` 重建全部源。
"""

from __future__ import annotations

import argparse

from .source_sim import SOURCE, SourceError, SourceStore

ACME = "partner-acme"
ORION = "partner-orion"


def _seed_acme(store: SourceStore) -> None:
    st = store.get_or_create(ACME, "ACME 合作方共享日历")
    if st.events:
        return
    # 固定快照号 1..N：每条 upsert 递增一次 snapshot_id
    # 事件以 UTC 整数分钟（相对 epoch 2026-01-01T00:00Z）给出
    store.upsert(ACME, 101, "ACME 周会", 300, 360)              # 01-01 05:00-06:00 UTC
    store.upsert(ACME, 102, "ACME 需求评审", 540, 600)          # 09:00-10:00 UTC
    store.upsert(ACME, 103, "ACME 跨午夜交接", 1350, 1410)      # 01-01 22:30Z -> 01-02 23:30? 跨午夜
    store.upsert(ACME, 104, "ACME 设计同步", 840, 900)          # 14:00-15:00 UTC
    store.upsert(ACME, 105, "ACME 迭代回顾", 1080, 1140)        # 18:00-19:00 UTC


def _seed_orion(store: SourceStore) -> None:
    st = store.get_or_create(ORION, "Orion 合作方共享日历")
    if st.events:
        return
    # 故意使用与 ACME 相同的数字事件号，验证「源身份不同 => 不同镜像事件」
    store.upsert(ORION, 1, "Orion 站会", 330, 360)      # 05:30-06:00 UTC
    store.upsert(ORION, 2, "Orion 评审", 600, 660)      # 10:00-11:00 UTC
    store.upsert(ORION, 3, "Orion 分享会", 900, 960)    # 15:00-16:00 UTC


def seed_source(reset: bool = False) -> dict[str, int]:
    if reset:
        SOURCE.reset()
    _seed_acme(SOURCE)
    _seed_orion(SOURCE)
    return {
        "sources": len(SOURCE.list_sources()),
        "acme_events": sum(1 for e in SOURCE.get(ACME).events.values() if not e.deleted),
        "orion_events": sum(1 for e in SOURCE.get(ORION).events.values() if not e.deleted),
    }


def main() -> None:  # pragma: no cover - CLI
    parser = argparse.ArgumentParser(description="初始化只读订阅源 demo 数据")
    parser.add_argument("--reset", action="store_true", help="重建全部源")
    args = parser.parse_args()
    counts = seed_source(reset=args.reset)
    print(f"[source-seed] 完成：{counts}")


if __name__ == "__main__":  # pragma: no cover
    main()
