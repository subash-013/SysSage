import type { Config } from 'tailwindcss';

const token = (name: string): string => `rgb(var(--${name}) / <alpha-value>)`;

export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        bg: token('bg'),
        sidebar: token('sidebar'),
        surface: token('surface'),
        'surface-hover': token('surface-hover'),
        fg: token('fg'),
        muted: token('muted'),
        line: token('line'),
        accent: token('accent'),
        'accent-fg': token('accent-fg'),
        bubble: token('bubble'),
        chip: token('chip'),
        'chip-fg': token('chip-fg'),
        danger: token('danger'),
        success: token('success'),
        warning: token('warning'),
      },
      maxWidth: { chat: '768px' },
      width: { sidebar: '280px' },
    },
  },
  plugins: [],
} satisfies Config;
