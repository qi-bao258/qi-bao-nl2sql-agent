/**
 * Tailwind CSS 主题配置
 * 定义前端项目的字体、颜色和阴影扩展
 */
import type { Config } from "tailwindcss";

export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      fontFamily: {
        sans: [
          '"Noto Sans SC"',
          '"PingFang SC"',
          '"Microsoft YaHei"',
          "sans-serif",
        ],
        mono: ['"JetBrains Mono"', '"SFMono-Regular"', "Consolas", "monospace"],
      },
      colors: {
        parchment: "#f6f9f7",
        ink: "#192e29",
        soot: "#2d2925",
        moss: "#176553",
        brass: "#b48638",
        tomato: "#d64e3a",
        mist: "#d8ddd2",
      },
      boxShadow: {
        line: "0 1px 0 rgba(32, 32, 29, 0.08)",
        panel: "0 24px 70px rgba(45, 41, 37, 0.16)",
      },
    },
  },
  plugins: [],
} satisfies Config;
