import { useTheme, type ThemeChoice } from '../hooks/useTheme';
import { cn } from '../lib/cn';
import { MonitorIcon, MoonIcon, SunIcon } from './icons';

const OPTIONS: { value: ThemeChoice; label: string; icon: () => JSX.Element }[] = [
  { value: 'light', label: 'Light theme', icon: SunIcon },
  { value: 'system', label: 'System theme', icon: MonitorIcon },
  { value: 'dark', label: 'Dark theme', icon: MoonIcon },
];

/** Three-way switch: light, follow the system, dark. The choice is remembered per browser. */
export function ThemeToggle() {
  const { theme, setTheme } = useTheme();
  return (
    <div
      role="group"
      aria-label="Colour theme"
      className="flex items-center rounded-full border border-line bg-surface p-0.5"
    >
      {OPTIONS.map(({ value, label, icon: Icon }) => {
        const active = theme === value;
        return (
          <button
            key={value}
            type="button"
            aria-label={label}
            aria-pressed={active}
            title={label}
            onClick={() => setTheme(value)}
            className={cn(
              'rounded-full p-1.5 transition',
              active ? 'bg-accent text-accent-fg shadow-sm' : 'text-muted hover:text-fg',
            )}
          >
            <Icon />
          </button>
        );
      })}
    </div>
  );
}
