import type { Config } from "tailwindcss";
import { palette } from "./src/style/palette";

export default {
  content: ["./index.html", "./src/**/*.{vue,ts,tsx}"],
  theme: {
    // 直角、细线：除了圆点和图标按钮，不用圆角
    borderRadius: { none: "0", sm: "0", DEFAULT: "0", md: "0", lg: "0", xl: "0", "2xl": "0", "3xl": "0", full: "9999px" },
    boxShadow: { none: "none", sm: "none", DEFAULT: "none", md: "none", lg: "0 0 0 1px #1e1e1e", xl: "0 0 0 1px #1e1e1e", "2xl": "0 0 0 1px #1e1e1e" },
    extend: {
      colors: {
        ...palette,
        canvas: { bg: palette.ink, node: palette.white, border: palette.neutral[200], dirty: palette.rose[600], locked: palette.emerald[600] },
      },
      fontFamily: {
        sans: ['"Hanken Grotesk Variable"', '"Noto Sans SC Variable"', '"PingFang SC"', '"Microsoft YaHei"', "sans-serif"],
        // 数字和字母落在 Bodoni，汉字落在思源宋体
        serif: ['"Hanken Grotesk Variable"', '"Noto Sans SC Variable"', '"PingFang SC"', '"Microsoft YaHei"', "sans-serif"],
        mono: ['"JetBrains Mono"', "Menlo", "monospace"],
      },
    },
  },
  plugins: [],
} satisfies Config;
