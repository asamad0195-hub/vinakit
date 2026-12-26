/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{js,jsx}'],
  theme: {
    extend: {
      colors: {
        ink: {
          900: '#070b14',
          850: '#0a1020',
          800: '#0e1626',
          700: '#152036',
          600: '#1d2b44',
          500: '#2a3b57',
        },
        accent: {
          DEFAULT: '#4cc9d9',
          soft: '#8ee3ed',
          dim: '#1d6f7c',
        },
        good: '#34d399',
        warn: '#f5b547',
        bad: '#fb7185',
      },
      fontFamily: {
        sans: ['"IBM Plex Sans"', 'ui-sans-serif', 'system-ui', 'sans-serif'],
        mono: ['"IBM Plex Mono"', 'ui-monospace', 'SFMono-Regular', 'monospace'],
      },
      fontSize: {
        '2xs': ['0.6875rem', { lineHeight: '1rem' }],
      },
    },
  },
  plugins: [],
}
