/** @type {import('tailwindcss').Config} */

// Colours come from the CSS custom properties in index.css, as RGB channel
// triplets, so that one token definition serves both themes and Tailwind's
// opacity modifiers (bg-surface-2/60) still work.
const token = (name) => `rgb(var(--${name}) / <alpha-value>)`

export default {
  darkMode: 'class',
  content: ['./index.html', './src/**/*.{js,jsx}'],
  theme: {
    extend: {
      colors: {
        surface: {
          0: token('surface-0'),
          1: token('surface-1'),
          2: token('surface-2'),
          3: token('surface-3'),
        },
        line: {
          DEFAULT: token('border'),
          strong: token('border-strong'),
        },
        ink: {
          1: token('text-1'),
          2: token('text-2'),
          3: token('text-3'),
        },
        accent: {
          DEFAULT: token('accent'),
          strong: token('accent-strong'),
          wash: token('accent-wash'),
        },
        good: { DEFAULT: token('good'), wash: token('good-wash') },
        warn: { DEFAULT: token('warn'), wash: token('warn-wash') },
        bad: { DEFAULT: token('bad'), wash: token('bad-wash') },
      },
      boxShadow: {
        panel: 'var(--shadow-panel)',
      },
      fontFamily: {
        sans: ['"IBM Plex Sans"', 'ui-sans-serif', 'system-ui', 'sans-serif'],
        mono: ['"IBM Plex Mono"', 'ui-monospace', 'SFMono-Regular', 'monospace'],
      },
      fontSize: {
        // The old 2xs (11px) was too small for the contrast it was given.
        // It stays for dense numeric tables, but the floor for prose is xs.
        '2xs': ['0.6875rem', { lineHeight: '1rem' }],
      },
    },
  },
  plugins: [],
}
