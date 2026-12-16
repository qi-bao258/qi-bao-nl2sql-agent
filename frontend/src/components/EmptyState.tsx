import { useState, type ReactNode } from "react";
import {
    ArrowUpRight,
    Bookmark,
    Boxes,
    ChartNoAxesCombined,
    CircleHelp,
    RotateCcw,
    UsersRound,
} from "lucide-react";
import { MarketArt } from "./MarketArt";
import { topics } from "../lib/questions";

const icons = [ChartNoAxesCombined, Boxes, UsersRound, RotateCcw];
type Props = {
    children: ReactNode;
    onUseExample: (q: string) => void;
    onHelp: () => void;
    favorites: string[];
    toggle: (q: string) => void;
};

export function EmptyState({ children, onUseExample, onHelp, favorites, toggle }: Props) {
    const [topic, setTopic] = useState(0);
    const Icon = icons[topic];
    return (
        <section className="welcome">
            <div className="intro">
                <div>
                    <h1>
                        今天想了解哪些<span>经营数据？</span>
                    </h1>
                    <p>用日常语言提问，查看销售趋势、渠道表现和退款明细。</p>
                </div>
                <MarketArt />
            </div>
            {children}
            <div className="flex items-center justify-between mt-8 mb-4">
                <h2 className="font-semibold text-base">试试这些问题</h2>
                <button className="text-action" onClick={onHelp}>
                    <CircleHelp size={15} />
                    提问指南
                </button>
            </div>
            <div className="segments" aria-label="问题分类">
                {topics.map(({ name }, i) => (
                    <button key={name} aria-pressed={topic === i} onClick={() => setTopic(i)}>
                        {name}
                    </button>
                ))}
            </div>
            <div className="sample-grid">
                {topics[topic].questions.map((q) => (
                    <div key={q} className="sample">
                        <button className="sample-body" onClick={() => onUseExample(q)}>
                            <Icon size={18} />
                            <span>{q}</span>
                            <ArrowUpRight size={15} />
                        </button>
                        <button
                            className="tool"
                            title={favorites.includes(q) ? "取消收藏" : "收藏问题"}
                            aria-pressed={favorites.includes(q)}
                            onClick={() => toggle(q)}
                        >
                            <Bookmark size={16} fill={favorites.includes(q) ? "currentColor" : "none"} />
                        </button>
                    </div>
                ))}
            </div>
        </section>
    );
}
