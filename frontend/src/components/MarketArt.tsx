/** 工作台与登录页共用的小店插画，纯本地 SVG。 */
export function MarketArt() {
    return (
        <svg aria-hidden="true" viewBox="0 0 400 190" className="market-art">
            <path fill="#e3eee4" d="M17 166Q38 101 85 110T153 71Q206-8 286 50T385 166Z" />
            <circle cx="308" cy="52" r="31" fill="#ffd681" />
            <g fill="none" stroke="#679b84" strokeWidth="2" strokeLinecap="round">
                <path d="M18 121L77 65 113 84 172 27" strokeDasharray="4 6" />
                <path d="M160 27h12v12M49 43h12m-6-6v12M354 73h12m-6-6v12" />
                <path d="M20 167h365" />
            </g>
            <g fill="#86b7a1">
                <rect x="47" y="135" width="15" height="30" rx="3" />
                <rect x="69" y="110" width="15" height="55" rx="3" />
                <rect x="91" y="92" width="15" height="73" rx="3" />
            </g>
            <g stroke="#174b40" strokeWidth="2.6" strokeLinejoin="round" strokeLinecap="round">
                <rect x="134" y="70" width="144" height="95" fill="#fffbeb" />
                <path d="M278 70h23v95h-23z" fill="#8ac2ab" />
                <rect x="151" y="102" width="56" height="44" rx="3" fill="#b6dfd4" />
                <path d="M159 128l15-15m-5 19 13-13" stroke="#fff" strokeWidth="4" />
                <path d="M145 145h68v7h-68z" fill="#eba562" />
                <rect x="222" y="101" width="38" height="64" rx="2" fill="#256b58" />
                <path d="M229 108h24v26h-24z" fill="#a7d6c4" />
                <path d="M232 143h4" stroke="#fff" />
                <path d="M121 76l21-36h128l21 36z" fill="#eb8748" />
                <path d="M270 40h20l23 36h-22z" fill="#c86e37" />
                <path d="M291 76h22v5q0 13-22 10z" fill="#dc7842" />
                {[0, 1, 2, 3, 4, 5].map((i) => (
                    <path
                        key={i}
                        d={
                            "M" +
                            (142 + (i * 128) / 6) +
                            " 40h21.333L" +
                            (121 + ((i + 1) * 170) / 6) +
                            " 76v4a14.167 14.167 0 0 1 -28.334 0v-4Z"
                        }
                        fill={i % 2 ? "#fff6de" : "#f19654"}
                    />
                ))}
                <rect x="178" y="20" width="62" height="29" rx="7" fill="#245d50" />
                <path d="M193 39l11-8 9 5 12-10m-7 0h7v7" stroke="#fff" fill="none" />
                <path d="M332 166v-47" fill="none" />
                <path d="M332 151q-32-3-29-31 28 4 29 31m1-10q30-8 26-37-31 5-26 37" fill="#61a68a" />
                <path d="M308 142h43l-6 24h-31z" fill="#efab68" />
                <rect x="89" y="133" width="53" height="33" rx="2" fill="#f3b366" />
                <path d="M108 133h12v13h-12z" fill="#fff4d7" />
                <path d="M125 152h8" />
            </g>
        </svg>
    );
}
