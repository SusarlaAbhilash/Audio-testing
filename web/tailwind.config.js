/** Design tokens for AUDIO FUSION (dark studio theme). */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        ground: "#0A0E13",
        panel: "#111821",
        panel2: "#0D131B",
        hover: "#161F2B",
        line: "#1B2533",
        line2: "#2A3A4F",
        ink: "#E6EDF5",
        soft: "#B7C3D1",
        muted: "#93A1B3",
        accent: { DEFAULT: "#34D3BE", ink: "#06231F", deep: "#1D4A44", wash: "#0E1A1A" },
        amber: { DEFAULT: "#F2B84B", deep: "#5A4520" },
        danger: "#F3A3A3",
      },
      fontFamily: {
        sans: ["Inter", "system-ui", "Noto Sans Telugu", "Nirmala UI", "Gautami", "Vani", "sans-serif"],
        display: ["'Space Grotesk'", "Inter", "sans-serif"],
      },
    },
  },
  plugins: [],
};
