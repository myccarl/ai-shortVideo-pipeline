import type { Config } from "tailwindcss";
import { palette } from "./src/style/palette";

export default {
  content: ["./index.html", "./src/**/*.{vue,ts,tsx}"],
  theme: {
    // 直角、细线：除了圆点和图标按钮，不用圆角
    borderRadius: { none: "0", sm: "1px", DEFAULT: "1px", md: "2px", lg: "2px", xl: "2px", "2xl": "2px", "3xl": "2px", full: "9999px" },
    boxShadow: {
      none: "none",
      sm: "0 1px 2px rgba(12, 23, 48, 0.05)",
      DEFAULT: "0 2px 8px rgba(12, 23, 48, 0.07)",
      md: "0 8px 24px rgba(12, 23, 48, 0.08)",
      lg: "0 14px 36px rgba(12, 23, 48, 0.1)",
      xl: "0 22px 54px rgba(12, 23, 48, 0.14)",
      "2xl": "0 30px 72px rgba(12, 23, 48, 0.18)",
    },
    extend: {
      colors: {
        ...palette,
        canvas: { bg: palette.ink, node: palette.white, border: palette.neutral[200], dirty: palette.rose[600], locked: palette.emerald[600] },
      },
      fontFamily: {
        sans: ['"PingFang SC"', '"Microsoft YaHei"', "system-ui", "sans-serif"],
        // 数字和字母落在 Bodoni，汉字落在思源宋体
        serif: ['"Bodoni Moda Variable"', '"Noto Serif SC Variable"', '"Songti SC"', "SimSun", "serif"],
        mono: ['"JetBrains Mono"', "Menlo", "monospace"],
      },
    },
  },
  plugins: [],
} satisfies Config;
