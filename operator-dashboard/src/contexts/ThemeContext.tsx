/* eslint-disable react-refresh/only-export-components -- intentional mixed export: context Provider component + `useTheme` hook share this module by design (HMR/DX rule, not correctness). */
import { createContext, useContext, useEffect, useState, ReactNode } from 'react';
import { onMediaQueryChange } from '@/utils/mediaQuery';

type Theme = 'light' | 'dark' | 'system';

interface ThemeContextType {
  theme: Theme;
  setTheme: (theme: Theme) => void;
  actualTheme: 'light' | 'dark';
}

const ThemeContext = createContext<ThemeContextType | undefined>(undefined);

export function ThemeProvider({ children }: { children: ReactNode }) {
  const [theme, setTheme] = useState<Theme>(() => {
    const stored = localStorage.getItem('theme') as Theme;
    return stored || 'system';
  });

  const [actualTheme, setActualTheme] = useState<'light' | 'dark'>('light');

  useEffect(() => {
    const root = window.document.documentElement;

    const getSystemTheme = (): 'light' | 'dark' => {
      return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
    };

    const applyTheme = (newTheme: Theme) => {
      root.classList.remove('light', 'dark');

      const effectiveTheme = newTheme === 'system' ? getSystemTheme() : newTheme;

      root.classList.add(effectiveTheme);
      setActualTheme(effectiveTheme);

      localStorage.setItem('theme', newTheme);
    };

    applyTheme(theme);

    // Listen for system theme changes if using system theme
    if (theme === 'system') {
      const mediaQuery = window.matchMedia('(prefers-color-scheme: dark)');
      const handleChange = () => applyTheme('system');

      // Legacy-safe (Safari < 14 has only addListener; calling the modern method threw, #363).
      return onMediaQueryChange(mediaQuery, handleChange);
    }
  }, [theme]);

  return (
    <ThemeContext.Provider value={{ theme, setTheme, actualTheme }}>
      {children}
    </ThemeContext.Provider>
  );
}

export function useTheme() {
  const context = useContext(ThemeContext);
  if (context === undefined) {
    throw new Error('useTheme must be used within a ThemeProvider');
  }
  return context;
}
