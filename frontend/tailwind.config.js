/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      fontFamily: {
        sans: ["Inter", "ui-sans-serif", "system-ui", "-apple-system", "Segoe UI", "Roboto", "Helvetica Neue", "Arial", "sans-serif"],
        mono: ["JetBrains Mono", "ui-monospace", "SFMono-Regular", "Menlo", "monospace"],
      },
      colors: {
        navy: { 950: "#06142a", 900: "#0b1f3a", 800: "#12294b", 700: "#1a3660", 600: "#244a80" },
        brand: { 50: "#eef4ff", 100: "#dbe7ff", 200: "#bcd2ff", 500: "#3b6fe0", 600: "#2557c7", 700: "#1d46a3" },
        surface: { DEFAULT: "#ffffff", muted: "#f4f6fa", sunken: "#eef1f6" },
        border: "#e2e7ef",
        ink: { DEFAULT: "#0f1b2d", muted: "#55657e", faint: "#8a97ab" },
      },
      boxShadow: { card: "0 1px 2px rgba(15,27,45,0.04), 0 1px 1px rgba(15,27,45,0.03)" },
      fontSize: { "2xs": ["0.6875rem", "1rem"] },
    },
  },
  plugins: [],
};
