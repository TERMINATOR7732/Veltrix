/** @type {import('tailwindcss').Config} */
export default {
  content: [
    "./index.html",
    "./src/**/*.{js,ts,jsx,tsx}",
  ],
  darkMode: 'class',
  theme: {
    extend: {
      colors: {
        app: '#090A0F',
        surface: {
          DEFAULT: '#11131A',
          elevated: '#181B24',
          sunken: '#0D0E14',
        },
        border: {
          subtle: '#1F232E',
          strong: '#323849',
        },
        text: {
          primary: '#F1F3F9',
          secondary: '#9BA3B8',
          muted: '#646C82',
        },
        semantic: {
          verified: '#059669',
          projected: '#06B6D4',
          forecast: '#8B5CF6',
          warning: '#F59E0B',
          danger: '#EF4444',
          info: '#3B82F6',
          unverified: '#94A3B8',
        },
      },
      fontFamily: {
        sans: ['Inter', '-apple-system', 'BlinkMacSystemFont', '"Segoe UI"', 'Roboto', 'sans-serif'],
        mono: ['JetBrains Mono', '"Fira Code"', 'Menlo', 'Monaco', 'Consolas', 'monospace'],
      },
    },
  },
  plugins: [],
}
