/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        void: "#04060d",
        midnight: {
          950: "#050912",
          900: "#070d1c",
          850: "#0a1226",
          800: "#0d1731",
          700: "#122149",
          600: "#1a2e66",
          500: "#27408c",
        },
        glow: {
          DEFAULT: "#6f8cff",
          soft: "#8fa6ff",
          deep: "#3b5bdb",
        },
        ink: {
          DEFAULT: "#e7ebf7",
          muted: "#8d97b3",
          faint: "#5b6480",
        },
      },
      fontFamily: {
        sans: ["Inter", "ui-sans-serif", "system-ui", "sans-serif"],
        mono: ["JetBrains Mono", "ui-monospace", "SFMono-Regular", "monospace"],
      },
      boxShadow: {
        glow: "0 0 0 1px rgba(111,140,255,0.28), 0 0 24px -6px rgba(111,140,255,0.55)",
        "glow-sm": "0 0 0 1px rgba(111,140,255,0.18), 0 0 16px -8px rgba(111,140,255,0.5)",
        "glow-lg": "0 0 0 1px rgba(111,140,255,0.35), 0 0 48px -8px rgba(111,140,255,0.55)",
        panel: "inset 0 1px 0 rgba(255,255,255,0.03), 0 24px 60px -30px rgba(0,0,0,0.9)",
      },
      backgroundImage: {
        "control": "linear-gradient(180deg, rgba(26,46,102,0.85) 0%, rgba(13,23,49,0.95) 100%)",
        "control-hover": "linear-gradient(180deg, rgba(35,61,131,0.95) 0%, rgba(16,28,60,1) 100%)",
        "grid-lines":
          "linear-gradient(rgba(111,140,255,0.045) 1px, transparent 1px), linear-gradient(90deg, rgba(111,140,255,0.045) 1px, transparent 1px)",
      },
      backgroundSize: {
        grid: "56px 56px",
      },
      keyframes: {
        "pulse-glow": {
          "0%, 100%": { boxShadow: "0 0 0 1px rgba(111,140,255,0.35), 0 0 22px -6px rgba(111,140,255,0.5)" },
          "50%": { boxShadow: "0 0 0 1px rgba(111,140,255,0.55), 0 0 34px -2px rgba(111,140,255,0.75)" },
        },
        "fade-up": {
          "0%": { opacity: "0", transform: "translateY(6px)" },
          "100%": { opacity: "1", transform: "translateY(0)" },
        },
        shimmer: {
          "0%": { backgroundPosition: "-200% 0" },
          "100%": { backgroundPosition: "200% 0" },
        },
      },
      animation: {
        "pulse-glow": "pulse-glow 2.6s ease-in-out infinite",
        "fade-up": "fade-up 0.25s ease-out both",
        shimmer: "shimmer 2s linear infinite",
      },
    },
  },
  plugins: [],
};
