"""联调临时工具：向 index.html 注入自动提问脚本（截图后需还原备份）"""

import io
import sys

MODE = sys.argv[1] if len(sys.argv) > 1 else "inject"
P = "frontend/index.html"
BAK = ".workbuddy/index.html.bak"

if MODE == "inject":
    html = io.open(P, encoding="utf-8").read()
    script = '''    <script>
      // 联调临时脚本：自动两轮提问，验证多轮记忆的"改写问题"步骤条（截图后移除）
      (function () {
        const dbg = (msg) => {
          let el = document.getElementById("e2e-debug");
          if (!el) {
            el = document.createElement("div");
            el.id = "e2e-debug";
            el.style.cssText = "position:fixed;top:4px;left:50%;transform:translateX(-50%);z-index:9999;background:#000;color:#0f0;font:12px monospace;padding:4px 10px;border-radius:4px;";
            document.body.appendChild(el);
          }
          el.textContent = "E2E: " + msg;
        };
        window.addEventListener("error", (e) => dbg("JS错误: " + e.message));
        const setNativeValue = (el, value) => {
          const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set;
          setter.call(el, value);
          el.dispatchEvent(new Event("input", { bubbles: true }));
        };
        const observeText = (marker) => new Promise((resolve) => {
          const obs = new MutationObserver(() => {
            if (document.body.innerText.includes(marker)) { obs.disconnect(); resolve(); }
          });
          obs.observe(document.body, { childList: true, subtree: true, characterData: true });
          if (document.body.innerText.includes(marker)) { obs.disconnect(); resolve(); }
        });
        const ask = async (text) => {
          const ta = document.querySelector("textarea");
          setNativeValue(ta, text);
          await new Promise((r) => setTimeout(r, 300));
          dbg("提交: " + text);
          document.querySelector("form").requestSubmit();
        };
        const run = async () => {
          try {
            // placeholder 不在 innerText 里，改用元素轮询等待 React 挂载
            while (!document.querySelector("textarea")) {
              await new Promise((r) => setTimeout(r, 100));
            }
            dbg("已挂载");
            await ask("统计华北地区的销售总额");
            await observeText("运行中");
            dbg("第一轮运行中");
            await observeText("就绪");
            dbg("第一轮完成");
            await ask("那华东呢");
            await observeText("运行中");
            await observeText("就绪");
            dbg("第二轮完成，定位第二轮改写节点");
            // 等最后的滚动动画结束，再把"第二个改写问题节点"（第二轮，应为绿色）滚到视口中央
            await new Promise((r) => setTimeout(r, 2500));
            const rewriteNodes = [...document.querySelectorAll("div.absolute")]
              .filter((d) => d.textContent.trim() === "改写问题");
            dbg("改写节点数: " + rewriteNodes.length);
            if (rewriteNodes.length >= 2) {
              rewriteNodes[1].scrollIntoView({ block: "center", behavior: "auto" });
            }
            await new Promise((r) => setTimeout(r, 800));
          } catch (e) { dbg("异常: " + e.message); }
        };
        run();
      })();
    </script>
  </body>'''
    if "联调临时脚本" not in html:
        html = html.replace("  </body>", script)
        io.open(P, "w", encoding="utf-8").write(html)
    print("injected:", "联调临时脚本" in io.open(P, encoding="utf-8").read())
else:
    html = io.open(BAK, encoding="utf-8").read()
    io.open(P, "w", encoding="utf-8").write(html)
    print("restored:", "联调临时脚本" not in io.open(P, encoding="utf-8").read())
