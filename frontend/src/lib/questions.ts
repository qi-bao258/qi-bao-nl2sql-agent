export const metrics = [
    ["销售额", "GMV · 成交额", "按下单时间汇总订单金额，未扣除退款。"],
    ["订单量", "订单数", "按下单时间统计不同的订单编号，包含后续退款的订单。"],
    ["销量", "售出件数", "订单中商品件数之和，未扣除退款件数。"],
    ["客单价", "AOV · 平均订单金额", "销售额 ÷ 订单量。每笔订单算一次。"],
    ["件单价", "平均单价", "销售额 ÷ 销量。每件商品算一次。"],
    ["连带率", "单均件数", "销量 ÷ 订单量，表示每笔订单平均买几件。"],
    ["购买人数", "买家数", "统计期内至少下单一次的不同客户数，排除空客户编号。"],
    ["复购率", "重复购买率", "同一期间、同一分组内，下单至少两笔的客户数 ÷ 购买人数。"],
    ["退款金额", "退款总额", "按退款发生时间汇总，包含此前订单在本期发生的退款。"],
    ["退款订单数", "退款订单量", "按退款发生时间去重计数，同一笔订单多次退款只算一次。"],
    ["退款率", "订单退款率", "本期下单且发生过退款的订单数 ÷ 本期订单量，包含跨期和部分退款。"],
    ["退款金额率", "金额退款率", "本期下单订单的累计退款金额 ÷ 本期销售额，包含跨期退款。"],
    [
        "净销售额",
        "实际销售额",
        "本期销售额减去这些订单截至数据最新日的累计退款。若要按收支发生期统计，请明确说明。",
    ],
];

export const topics = [
    {
        name: "销售分析",
        questions: [
            "2025 年各季度的销售额趋势如何？",
            "2025 年各大区的销售额从高到低排序",
            "2025 年 4 月销售额环比增长了多少？",
            "2026 年第一季度的订单量是多少？",
        ],
    },
    {
        name: "商品表现",
        questions: [
            "2025 年销量最高的五款商品是哪些？",
            "各品类的总销量从高到低怎么排？",
            "苹果品牌各季度的销售额是多少？",
            "各品类的平均每单购买件数是多少？",
        ],
    },
    {
        name: "渠道与客户",
        questions: [
            "各渠道的平均订单金额分别是多少？",
            "2025 年各渠道的销售额占比是多少？",
            "2025 年 1 月的客户复购率是多少？",
            "不同会员等级的订单量分别是多少？",
        ],
    },
    {
        name: "退款分析",
        questions: [
            "2026 年上半年每个月的退款金额是多少？",
            "华北地区的退款原因分布如何？",
            "2025 年 1 月下单的订单退款率是多少？",
            "2025 年各渠道的净销售额分别是多少？",
        ],
    },
];

export function questionFor(period: string, metric: string, dimension: string) {
    if (dimension === "汇总") return period + "的" + metric + "是多少？";
    if (["月份", "季度"].includes(dimension))
        return period + "按" + dimension + "统计" + metric + "，按时间升序排列";
    return period + "各" + dimension + "的" + metric + "是多少？按" + metric + "从高到低排序";
}

export function loadFavorites(scope: string): string[] {
    try {
        const stored = JSON.parse(localStorage.getItem("shopkeeper.questions:" + scope) ?? "[]");
        return Array.isArray(stored) ? stored.filter((item) => typeof item === "string") : [];
    } catch {
        return [];
    }
}

export function saveFavorites(scope: string, questions: string[]) {
    localStorage.setItem("shopkeeper.questions:" + scope, JSON.stringify(questions));
}
