"""三分钟模拟盘提交前只读检查。本地拒绝不代表交易所拒单。"""

# 只有这些明确的入场限制可在证实未发送后跳过。下一笔仍须从新账户快照开始。
SKIP = {
    "entry_expired": "报价或入场时限已过",
    "entry_catalog": "本币合约资格已变化",
    "entry_lot": "本币张数或价格步长不符",
    "entry_spec": "本币规格或杠杆已变化",
    "entry_exchange": "本币超出交易所数量上限",
    "entry_target": "本笔超过最新目标额度",
    "entry_gross_cap": "本笔超过最新组合名义额度",
    "entry_seat_gross": "本笔超过按最新权益均分的单席名义额度",
    "entry_total_gross": "本笔与原仓预占合计超过最新组合名义额度",
    "entry_symbol_gross": "本笔超过最新单币名义上限",
    "entry_risk_cap": "本笔超过最新损失预算",
    "entry_margin_cap": "本笔超过最新保证金额度",
    "entry_available": "可用资金不足以覆盖本笔及预留",
    "held_risk_cap": "原仓已达风险边界，先复核原仓",
    "held_strategy_profit": "原仓触及止盈线，优先退出",
    "held_strategy_stop": "原仓触及止损线，优先退出",
    "held_stop": "原仓已触及保护线，优先退出",
    "held_stale": "原仓已到复评时刻，先复评",
}
# 账户、持仓或保护不再相符时，即使这笔没发，也不能按普通落选处理。
BLOCK = {
    "entry_leverage": "本币逐仓杠杆未核实",
    "held_pending_order": "原委托尚未核清",
    "held_position_set": "实际持仓币种与原账本不符",
    "held_open_orders": "提交前发现普通挂单",
    "held_protection_count": "原仓保护单数量不符",
    "held_seat_cap": "持仓席位与授权不符",
    "held_leg_issue": "原仓归属或退出状态异常",
    "held_position_size": "原仓净数量变化",
    "held_entry_price": "原仓均价变化",
    "held_protection": "原仓保护归属、方向、价格或数量不符",
    "held_snapshot": "提交前账户快照字段未核实",
    "held_inventory": "提交前原仓风控数据未核实",
    "entry_intent": "提交报文或截止时刻与核准意图不符",
}
CHECKS = (
    SKIP
    | BLOCK
    | {
        "entry_paused": "已暂停或进入收尾",
        "entry_market_read": "本币合约或杠杆读取暂不可用",
        "entry_account_read": "账户只读核验暂未完成",
        "entry_unverified": "提交前只读检查未完成",
    }
)


def unsent(row):
    """不得从缺少编号或时间推断未发送。旧记录没有本地证明时保留原语义。"""
    code = row.get("entryCheck")
    if (
        isinstance(code, str)
        and code in CHECKS
        and row.get("kind") == "order"
        and row.get("state") == "rejected"
        and row.get("source") in ("local", "fixture")
        and not row.get("ordId")
        and row.get("submittedAt") is None
    ):
        return code
    return None
