/**
 * 使用说明弹窗
 * 面向业务人员：介绍项目用途、数据来源、使用步骤、提问技巧与注意事项
 */
import { X } from "lucide-react";
import { useEffect } from "react";

type HelpDialogProps = {
  open: boolean;
  onClose: () => void;
};

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="space-y-1.5">
      <h3 className="text-sm font-semibold text-ink">{title}</h3>
      <div className="space-y-1.5 text-[13px] leading-5.5 text-ink/70">{children}</div>
    </section>
  );
}

export function HelpDialog({ open, onClose }: HelpDialogProps) {
  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-ink/45 px-4 backdrop-blur-sm"
      onClick={onClose}
      role="presentation"
    >
      <div
        className="flex max-h-[85vh] w-full max-w-xl flex-col border border-ink/15 bg-parchment shadow-panel"
        onClick={(event) => event.stopPropagation()}
        role="dialog"
        aria-modal="true"
        aria-label="使用说明"
      >
        <div className="flex shrink-0 items-center justify-between border-b border-ink/10 px-5 py-4">
          <div>
            <div className="text-base font-semibold text-ink">使用说明</div>
            <div className="text-xs text-ink/45">电商问数 Agent · shopkeeper-agent</div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="grid h-8 w-8 place-items-center rounded-full text-ink/50 transition hover:bg-ink/5 hover:text-ink"
            title="关闭"
            aria-label="关闭"
          >
            <X className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>

        <div className="min-h-0 flex-1 space-y-5 overflow-y-auto px-5 py-5">
          <Section title="这是什么">
            <p>
              一个用中文提问就能查销售数据的智能助手。你不需要会写 SQL，也不需要知道数据存在哪张表——
              直接像问同事一样问它，例如「2025 年第一季度的销售额是多少」，它会自动完成
              「听懂问题 → 找对数据 → 计算结果 → 用文字解释」四个步骤，
              并把每一步的推理过程和最终数字一起展示给你。
            </p>
            <p>
              所有查询都是只读的，助手只能「看」数据，不能修改或删除任何数据。
            </p>
          </Section>

          <Section title="如何使用">
            <ul className="list-disc space-y-1 pl-4">
              <li>
                第一步：在底部输入框用中文输入问题，回车或点发送按钮。不知道怎么问时，
                直接点空页面上的样例问题卡片即可。
              </li>
              <li>
                第二步：等待回答。过程中会显示「正在理解问题 → 检索 → 执行查询 → 生成答案」的进度，
                一般十几秒内完成，期间可点停止按钮取消。
              </li>
              <li>
                追问不需要重复背景：直接输入「那华东呢？」「第二季度呢？」，
                助手会自动沿用上一问的时间和指标；点「新会话」则从头开始。
              </li>
              <li>
                左侧「历史对话」保存最近的会话，点击可回看或继续，悬停可删除。
                服务器重启后多轮上下文也不会丢失（会话记忆已持久化存储）。
              </li>
              <li>
                顶部数据库图标打开「数据总览」弹窗：数仓 Tab 看有哪些表和多少数据，
                知识库 Tab 看已收录的商品资料，提问前先看一眼可以减少空结果。
              </li>
            </ul>
          </Section>

          <Section title="数据来源">
            <p>
              整条问数链路依赖三个相互独立的数据来源，各自承担不同环节：
              知识库负责「听懂问题」，元数据库负责「找对字段」，数仓负责「算出答案」。
              可在顶部「数据总览」弹窗中分别查看数仓与知识库的当前数据。
            </p>
            <ul className="list-disc space-y-2.5 pl-4">
              <li>
                <b>电商数仓（MySQL，dw 库）</b>
                <br />
                作用：存储大区/渠道、商品、会员、订单与退款等事实与维度表，
                是所有销量、销售额、GMV、退款率类问题的唯一计算来源。
                <br />
                适用场景：一切「算数字」的提问——按时间、地区、品类、渠道等维度查指标或排名。
                <br />
                流程位置：链路末端。生成的 SQL 在这里执行并返回结果，回答里的每个数字都出自此库。
                <br />
                注意限制：账号只读且 SQL 经白名单校验，仅放行单条 SELECT；
                <b>analyst 角色连接的是脱敏视图</b>（客户姓名打码、敏感列物理不可见），
                同一问题两种角色返回的数值一致，但客户明细列不同。
              </li>
              <li>
                <b>元数据库（MySQL，meta 库）</b>
                <br />
                作用：存储表结构、字段口径、指标定义与取值说明，
                相当于数仓的「数据地图」，帮助智能体把「各大区」「退款金额」翻译成正确的表和字段与计算口径。
                <br />
                适用场景：所有问数问题都会先经过它——只要需要生成 SQL，就依赖这里的口径描述。
                <br />
                流程位置：链路中段，位于问题理解之后、SQL 生成之前，决定「查哪张表、用哪个字段、按什么公式算」。
                <br />
                注意限制：它只提供定义不提供业务数值；若口径描述与数仓实际数据不一致，
                以数仓实际返回为准（发现口径问题应反馈维护者更新）。
              </li>
              <li>
                <b>商品知识库（采集管道 + Qdrant + Elasticsearch）</b>
                <br />
                作用：通过合规爬虫（遵守 robots.txt、限速采集、结构校验）从样例电商站点收集的商品资料，
                经清洗去重后入库，并建立语义向量与全文索引，用于扩展理解商品词，
                例如把「充电宝」对齐到具体品类、品牌别名归一。
                <br />
                适用场景：提问里包含口语化商品词、品牌别名或不确定的说法时，
                它负责让智能体「听懂」这些词对应哪些品类和商品。
                <br />
                流程位置：链路起点，位于问题改写之后的混合检索阶段；
                召回结果会作为上下文进入 SQL 生成，影响查询范围而非计算结果。
                <br />
                注意限制：知识库不扩充数仓数据本身——
                <b>知识库里存在的商品，数仓中不一定有对应订单</b>，
                此时查询返回空结果属正常现象，不代表出错。
              </li>
            </ul>
          </Section>

          <Section title="提问技巧">
            <p>一个问题包含三要素，回答会越准：<b>时间范围 + 指标 + 维度</b>。</p>
            <ul className="list-disc space-y-1 pl-4">
              <li>
                推荐问法：「2025 年第一季度各大区的销售额」「2026 年上半年退款率按品类排名」
                「iPhone 15 在 2025 年的月度销量趋势」。
              </li>
              <li>
                常用指标：销售额 / GMV、订单数、销量、退款金额、退款率、客单价；
                常用维度：大区、渠道、品类、品牌、会员等级、月份/季度。
              </li>
              <li>
                复杂问题拆开来问：先问「2025 年各季度总销售额」，再追问「其中手机数码品类占多少」，
                比一句话问「各品类各季度的销售额及占比」更容易得到准确结果。
              </li>
              <li>
                结果为空时，先确认口径：问「有哪些大区」「有哪些品类」，
                或者打开「数据总览」看看数仓里实际有哪些数据，再调整问法。
              </li>
            </ul>
          </Section>

          <Section title="注意事项">
            <ul className="list-disc space-y-1 pl-4">
              <li>
                <b>账号权限有区别</b>：admin 与 analyst 看到的汇总数字完全一致，
                但 analyst 无法查看客户姓名等敏感明细（系统自动脱敏），也无法触发知识库更新。
              </li>
              <li>
                <b>这是演示数据</b>：数仓中的订单为固定生成的样例数据，
                数字可用于体验和验证功能，不代表真实经营情况。
              </li>
              <li>
                <b>空结果不是故障</b>：问的时间范围或商品在样例数据中不存在时（如 2020 年的订单），
                助手会明确告诉你没有数据，换一个有数据的时间段即可。
              </li>
              <li>
                查询失败会自动重试（最多 3 次），仍然失败时会给出原因；
                若持续失败请联系维护者检查服务状态。
              </li>
            </ul>
          </Section>
        </div>

        <div className="shrink-0 border-t border-ink/10 px-5 py-3 text-right">
          <button
            type="button"
            onClick={onClose}
            className="h-9 border border-ink/15 bg-ink px-4 text-sm font-medium text-parchment transition hover:bg-soot"
          >
            知道了
          </button>
        </div>
      </div>
    </div>
  );
}
