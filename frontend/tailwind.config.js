/** @type {import('tailwindcss').Config} */
// Black and dark orange. The console is dark only, so status scales run the other way round from Tailwind's defaults:
// 50 is the tint behind a message, 200-300 its edge, 500-600 the marker, 700-900 text that is readable on black.
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    borderRadius: { none: "0", sm: "2px", DEFAULT: "3px", md: "5px", lg: "8px", full: "9999px" },
    extend: {
      fontFamily: {
        sans: ["Archivo Variable", "Helvetica Neue", "Arial", "sans-serif"],
        mono: ["IBM Plex Mono", "ui-monospace", "Menlo", "monospace"],
      },
      colors: {
        surface: { DEFAULT: "#0f0e0d", muted: "#181614", sunken: "#24211e" },
        border: "#2a2623",
        ink: { DEFAULT: "#ece7e1", muted: "#aaa097", faint: "#8d8379" },
        // 600 carries white text; 700 is the text and link colour.
        brand: { 50: "#22140b", 100: "#3a200f", 200: "#6e3712", 500: "#d9621b", 600: "#bf4f0f", 700: "#f0853f", 800: "#a8440b" },
        red: { 50: "#2b1210", 200: "#6b2820", 500: "#e5483b", 600: "#c93a2e", 700: "#ff8276", 800: "#ff9d93" },
        orange: { 50: "#2a1708", 200: "#6e3712", 500: "#f07f2f", 600: "#f07f2f", 700: "#f59a55" },
        amber: { 50: "#262010", 200: "#55471c", 300: "#6b5a24", 500: "#d9b23c", 600: "#d9b23c", 700: "#e8c25a", 800: "#e8c25a", 900: "#f0d588" },
        emerald: { 50: "#10241a", 200: "#23513a", 500: "#3fae71", 600: "#4dbb7e", 700: "#6fca94" },
        steel: { 50: "#121d29", 200: "#2b4562", 500: "#4f8ac9", 600: "#6fa3d8", 700: "#8db8e6" },
      },
      fontSize: { "2xs": ["0.6875rem", "1rem"] },
    },
  },
  plugins: [],
};
