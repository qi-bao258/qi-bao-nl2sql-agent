import { useEffect, useRef, useState } from "react";
import { ArrowRight, BookOpen, Database, Search, X } from "lucide-react";
import type { AdminPage } from "./AdminPanel";
import { metrics, questionFor } from "../lib/questions";

const pages = ["快速上手", "组合提问", "指标口径", "账号与模型", "常见问题"] as const;
export type GuidePage = (typeof pages)[number];
const faq = [
    [
        "看不到「立即注册」怎么办？",
        "工作台可能未开放注册。请联系管理员在「用户管理」中开通账号。自行注册只能获得分析师权限。",
    ],
    [
        "模型连接失败怎么办？",
        "管理员请核对服务地址、模型 ID、密钥权限和余额。轻量模型使用独立密钥时，请分别核对两把密钥。保存成功只说明格式通过，请点「测试连接」验证服务。分析师请把错误提示发给管理员，不要发送密码或密钥。",
    ],
    [
        "如何查看权限或删除账号？",
        "侧栏底部显示当前角色。点击「修改密码」，验证当前密码并输入两次新密码。保存后所有设备需重新登录。删除账号需要其他管理员在「用户管理」中操作。删除会话只清除本机记录，不会注销账号。",
    ],
    [
        "结果为空怎么办？",
        "先打开数据总览，确认有相关数据。试着扩大时间范围，或去掉品牌、地区等条件再查询。空值也可能是分母为零。",
    ],
    [
        "为什么同一个月的退款金额和净销售额对不上？",
        "退款金额按退款发生日统计，净销售额按下单日归集后续退款。可以明确要求按当月收支分别统计。",
    ],
    [
        "怎样核对或导出结果？",
        "展开执行流程或 SQL 查看查询过程。点击表头排序，用关键词筛选，再导出当前表格。筛选只改变表格与导出内容，图表和解读仍基于原查询结果。",
    ],
    [
        "订单数据如何导入？",
        "管理员打开数据总览，下载 CSV 模板并填写订单。选择 CSV 或 XLSX 文件，再点开始导入。请先核对列名和订单编号。若整批被拒绝，根据提示的行号与原因修正文件后再导入。",
    ],
    ["为什么看不到导入入口？", "只有管理员可以在数据总览中导入订单。分析师使用只读数据，客户信息经过脱敏。"],
    [
        "会话和收藏保存在哪里？",
        "保存在当前浏览器，按账号和角色区分，最多保留最近 50 个会话。删除会话只清除本机记录，不影响收藏，也不会清除服务端记忆。",
    ],
    [
        "问数太慢或失败怎么办？",
        "可以停止等待，缩短时间跨度或拆成多个问题。SQL 校验未通过时系统会尝试修正。持续失败时请记录提问和报错，联系维护人员。",
    ],
    [
        "能查广告投入、利润或转化率吗？",
        "当前订单与退款数据不足以计算广告投入、利润或访问转化率。请先确认是否有相应的成本、投放和流量数据。",
    ],
];

type Props = {
    initial: GuidePage;
    onClose: () => void;
    onUse: (q: string) => void;
    onData: () => void;
    onAdmin?: (page: AdminPage) => void;
};

export function HelpDialog({ initial, onClose, onUse, onData, onAdmin }: Props) {
    const modal = useRef<HTMLDialogElement>(null);
    const [page, setPage] = useState<GuidePage>(initial);
    const [term, setTerm] = useState("");
    const [period, setPeriod] = useState("2025 年");
    const [metric, setMetric] = useState("销售额");
    const [dimension, setDimension] = useState("渠道");
    const question = questionFor(period, metric, dimension);
    const matches = metrics.filter((m) => m.join(" ").toLowerCase().includes(term.trim().toLowerCase()));
    useEffect(() => {
        const dialog = modal.current!;
        dialog.showModal();
        return () => dialog.close();
    }, []);
    return (
        <dialog
            ref={modal}
            className="guide"
            aria-labelledby="guide-title"
            onCancel={onClose}
            onKeyDown={(e) => {
                if (e.key === "Escape" && !e.nativeEvent.isComposing) {
                    e.preventDefault();
                    onClose();
                }
            }}
            onClick={(e) => {
                if (e.target === modal.current) onClose();
            }}
        >
            <div className="guide-inner">
                <header className="flex items-center justify-between px-5 pt-4 pb-3">
                    <h2 id="guide-title" className="flex items-center gap-2 font-semibold text-lg">
                        <BookOpen size={19} />
                        使用说明
                    </h2>
                    <button aria-label="关闭说明" onClick={onClose} className="tool">
                        <X size={18} />
                    </button>
                </header>
                <nav className="segments px-5 pb-4 border-b border-ink/10" aria-label="说明目录">
                    {pages.map((p) => (
                        <button key={p} aria-pressed={page === p} onClick={() => setPage(p)}>
                            {p}
                        </button>
                    ))}
                </nav>
                <div key={page} className="guide-body">
                    {page === "快速上手" && (
                        <>
                            <h3>用一个问题开始分析</h3>
                            <p>先在「数据总览」确认时间范围。选一个示例填入输入框，按 Enter 发送，Shift + Enter 换行。</p>
                            <div className="preview">
                                <div className="flex flex-wrap gap-2 text-xs mb-3">
                                    {["时间 · 2025 年", "指标 · 销售额", "维度 · 渠道"].map((x) => (
                                        <span className="bg-white rounded-md px-2 py-1" key={x}>
                                            {x}
                                        </span>
                                    ))}
                                </div>
                                <strong>{questionFor("2025 年", "销售额", "渠道")}</strong>
                                <button
                                    className="text-action mt-3"
                                    onClick={() => onUse(questionFor("2025 年", "销售额", "渠道"))}
                                >
                                    填入这个问题 <ArrowRight size={15} />
                                </button>
                            </div>
                            <h3>在同一会话里追问</h3>
                            <p>
                                看到结果后，可以继续问“只看华东呢？”或“按月拆分看看”。换话题时新建会话，避免带入上次的条件。
                            </p>
                            <h3>核对结果，保存常用问题</h3>
                            <p>
                                查看表格、图表和
                                SQL，确认时间范围和统计口径。点击书签收藏问题，下次可从侧栏调出编辑。
                            </p>
                            <button className="text-action mt-4" onClick={onData}>
                                <Database size={15} />
                                查看可用数据
                            </button>
                        </>
                    )}
                    {page === "组合提问" && (
                        <>
                            <h3>选择分析范围</h3>
                            <p>先组合问题，再回到输入框补充品牌、地区或自定义日期。</p>
                            <div className="builder-fields">
                                <label>
                                    时间范围
                                    <select value={period} onChange={(e) => setPeriod(e.target.value)}>
                                        {[
                                            "2025 年",
                                            "2025 年第一季度",
                                            "2025 年上半年",
                                            "2026 年",
                                            "2026 年第一季度",
                                            "2026 年上半年",
                                            "最近 30 天",
                                            "本月",
                                            "上月",
                                        ].map((x) => (
                                            <option key={x}>{x}</option>
                                        ))}
                                    </select>
                                </label>
                                <label>
                                    分析指标
                                    <select value={metric} onChange={(e) => setMetric(e.target.value)}>
                                        {metrics.map(([x]) => (
                                            <option key={x}>{x}</option>
                                        ))}
                                    </select>
                                </label>
                                <label>
                                    分析维度
                                    <select value={dimension} onChange={(e) => setDimension(e.target.value)}>
                                        {[
                                            "汇总",
                                            "渠道",
                                            "大区",
                                            "品类",
                                            "品牌",
                                            "会员等级",
                                            "月份",
                                            "季度",
                                        ].map((x) => (
                                            <option key={x}>{x}</option>
                                        ))}
                                    </select>
                                </label>
                            </div>
                            <p>{metrics.find((m) => m[0] === metric)?.[2]}</p>
                            <div className="preview">
                                <div className="text-xs mb-2">问题预览</div>
                                <strong aria-live="polite">{question}</strong>
                            </div>
                            <button className="primary" onClick={() => onUse(question)}>
                                填入输入框 <ArrowRight size={16} />
                            </button>
                        </>
                    )}
                    {page === "指标口径" && (
                        <>
                            <label className="search-line">
                                <Search size={16} />
                                <input
                                    type="search"
                                    placeholder="搜索指标，例如 GMV、退款、客单价"
                                    aria-label="搜索指标"
                                    value={term}
                                    onChange={(e) => setTerm(e.target.value)}
                                />
                            </label>
                            <p className="my-3 text-xs">
                                共 {matches.length} 个指标 · 比率的分母为零时，结果为空。
                            </p>
                            {matches.map(([name, alias, description]) => (
                                <div className="metric-row" key={name}>
                                    <div>
                                        <b>{name}</b> <small>{alias}</small>
                                        <p>{description}</p>
                                    </div>
                                    <button
                                        className="text-action shrink-0"
                                        onClick={() => {
                                            setMetric(name);
                                            setPage("组合提问");
                                        }}
                                    >
                                        用它提问
                                        <ArrowRight size={14} />
                                    </button>
                                </div>
                            ))}
                            {!matches.length && (
                                <button className="text-action" onClick={() => setTerm("")}>
                                    没有找到匹配的指标，查看全部
                                </button>
                            )}
                        </>
                    )}
                    {page === "账号与模型" && (
                        <>
                            <h3>当前角色 · {onAdmin ? "管理员" : "分析师"}</h3>
                            <p>{onAdmin
                                ? "你可以查看完整数据、导入订单、管理成员和配置全站模型。左侧栏底部有两个管理入口，手机端先打开左上角菜单。"
                                : "你可以查询脱敏数据、追问、收藏问题和导出结果。导入订单、开通账号、删除账号或更换模型，请联系管理员。"}
                            </p>
                            <h3>注册与登录</h3>
                            <p>登录页有「立即注册」时，可创建分析师账号。用户名为 3–32 位中文、字母、数字、下划线或短横线。密码至少 8 个有效字符，最多 72 字节。没有注册入口时，请联系管理员。</p>
                            {onAdmin ? <>
                                <h3>管理工作台成员</h3>
                                <p>填写用户名和初始密码，再确认角色。默认创建分析师。选择管理员会授予完整数据和账号管理权限。</p>
                                <p className="mt-2">可停用、启用成员或重置密码。轻量版可展开「今日用量」查看问数次数和 Token。要删除成员，请在「工作台成员」中找到目标账号，点「删除」，输入你自己的管理员密码，再点「确认永久删除」。不能在此删除当前账号。</p>
                                <button className="text-action mt-2" onClick={() => onAdmin("用户管理")}>
                                    打开用户管理 <ArrowRight size={15} />
                                </button>
                                <h3>配置工作台模型</h3>
                                <ol className="list-decimal pl-5 space-y-1">
                                    <li>选择服务地址，填写服务商提供的主模型 ID 和 API Key。不要填写登录名或密码。</li>
                                    <li>轻量模型留空可复用主模型。使用不同密钥时，取消「共用主模型密钥」，填写轻量模型名称和密钥。</li>
                                    <li>点击「测试连接」验证服务，可能产生费用。再点击「保存工作台配置」，对所有成员的后续问数生效。</li>
                                </ol>
                                <p className="mt-2">轻量版可在面板下方展开「向量模型」，测试并保存后按提示重建索引。同一服务已配置的密钥留空可沿用，切换服务需重新填写。选择「恢复服务器环境配置」会清除网页保存的配置。</p>
                                <button className="text-action mt-2" onClick={() => onAdmin("模型配置")}>
                                    打开模型配置 <ArrowRight size={15} />
                                </button>
                            </> : <>
                                <h3>问数使用哪个模型？</h3>
                                <p>工作台统一提供模型，无需填写个人密钥。遇到模型未配置或连接失败，请将报错提示交给管理员，切勿发送密码或密钥。</p>
                            </>}
                            <h3>删除账号后会怎样？</h3>
                            <p>删除不可撤销，旧登录凭证无法再发起请求。浏览器中的历史和收藏、服务端会话记录、日志和已导入的数据仍会保留。同名新账号不会继承原账号的会话。</p>
                        </>
                    )}
                    {page === "常见问题" &&
                        faq.map(([q, a]) => (
                            <details key={q} className="border-b border-ink/10 py-3">
                                <summary className="cursor-pointer font-medium">{q}</summary>
                                <p className="pt-2">{a}</p>
                            </details>
                        ))}
                </div>
            </div>
        </dialog>
    );
}
