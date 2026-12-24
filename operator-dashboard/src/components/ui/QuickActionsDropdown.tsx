import { useState, useRef, useEffect, type CSSProperties, type KeyboardEvent } from 'react';
import { createPortal } from 'react-dom';
import { MoreVertical, Archive, Copy, Download, ExternalLink, Trash2, Edit, Eye } from 'lucide-react';

export interface QuickAction {
  label: string;
  icon?: 'archive' | 'copy' | 'download' | 'external' | 'delete' | 'edit' | 'view';
  onClick: () => void;
  variant?: 'default' | 'danger';
  dividerAfter?: boolean;
  hidden?: boolean; // Hide action until implemented
  /** Greys the action out and ignores clicks (e.g. while its mutation is pending). */
  disabled?: boolean;
}

interface QuickActionsDropdownProps {
  actions: QuickAction[];
  align?: 'left' | 'right';
  size?: 'sm' | 'md';
}

/** Approximate height of one menu row; used only to decide whether to open upward. */
const ROW_HEIGHT_PX = 40;
const MENU_GAP_PX = 8;

const ICON_MAP = {
  archive: Archive,
  copy: Copy,
  download: Download,
  external: ExternalLink,
  delete: Trash2,
  edit: Edit,
  view: Eye,
};

export function QuickActionsDropdown({ actions, align = 'right', size = 'md' }: QuickActionsDropdownProps) {
  const [isOpen, setIsOpen] = useState(false);
  const [menuStyle, setMenuStyle] = useState<CSSProperties>({});
  const menuRef = useRef<HTMLDivElement>(null);
  const dropdownRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);

  // Close on click outside
  useEffect(() => {
    const handleClickOutside = (event: MouseEvent) => {
      const target = event.target as Node;
      // The menu lives in a portal, so it is no longer a DOM descendant of the wrapper.
      if (!dropdownRef.current?.contains(target) && !menuRef.current?.contains(target)) {
        setIsOpen(false);
      }
    };
    // A fixed-position menu would drift away from its trigger if the page moved.
    const close = () => setIsOpen(false);

    if (isOpen) {
      document.addEventListener('mousedown', handleClickOutside);
      window.addEventListener('scroll', close, true);
      window.addEventListener('resize', close);
      return () => {
        document.removeEventListener('mousedown', handleClickOutside);
        window.removeEventListener('scroll', close, true);
        window.removeEventListener('resize', close);
      };
    }
  }, [isOpen]);

  /** Enabled action buttons in the (portaled) menu, in DOM order. */
  const enabledItems = (): HTMLButtonElement[] =>
    Array.from(menuRef.current?.querySelectorAll<HTMLButtonElement>('button:not([disabled])') ?? []);

  // The menu is portaled to the end of <body>, so Tab from the trigger would skip it.
  // Move focus to the first enabled item on open instead.
  useEffect(() => {
    if (isOpen) enabledItems()[0]?.focus();
  }, [isOpen]);

  /** ArrowDown/ArrowUp (wrapping), Home and End move focus between enabled items. */
  const handleMenuKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    const items = enabledItems();
    if (items.length === 0) return;
    const current = items.indexOf(document.activeElement as HTMLButtonElement);
    let next: number;
    if (e.key === 'ArrowDown') next = (current + 1) % items.length;
    else if (e.key === 'ArrowUp') next = (current - 1 + items.length) % items.length;
    else if (e.key === 'Home') next = 0;
    else if (e.key === 'End') next = items.length - 1;
    else return;
    e.preventDefault();
    items[next].focus();
  };

  /** Pins the menu to the trigger in viewport coordinates, opening upward when there is no room below. */
  const openMenu = () => {
    const rect = triggerRef.current?.getBoundingClientRect();
    if (rect) {
      const visibleCount = actions.filter((a) => !a.hidden).length;
      const needed = visibleCount * ROW_HEIGHT_PX + MENU_GAP_PX * 2;
      const opensUp = window.innerHeight - rect.bottom < needed && rect.top > window.innerHeight - rect.bottom;
      setMenuStyle({
        position: 'fixed',
        ...(opensUp
          ? { bottom: window.innerHeight - rect.top + MENU_GAP_PX }
          : { top: rect.bottom + MENU_GAP_PX }),
        ...(align === 'right'
          ? { right: window.innerWidth - rect.right }
          : { left: rect.left }),
      });
    }
    setIsOpen(true);
  };

  const handleAction = (action: QuickAction) => {
    action.onClick();
    setIsOpen(false);
  };

  const buttonSizeClasses = {
    sm: 'h-7 w-7',
    md: 'h-8 w-8',
  };

  const iconSizeClasses = {
    sm: 'h-3.5 w-3.5',
    md: 'h-4 w-4',
  };

  return (
    <div
      className="relative"
      ref={dropdownRef}
      // Escape inside this dropdown (trigger or an action) closes it and returns focus to
      // the trigger. Scoped to the wrapper so Escape elsewhere never steals focus back.
      onKeyDown={(e) => {
        if (e.key === 'Escape' && isOpen) {
          setIsOpen(false);
          triggerRef.current?.focus();
        }
      }}
    >
      {/* Trigger button */}
      <button
        ref={triggerRef}
        aria-label="More actions"
        aria-expanded={isOpen}
        onClick={(e) => {
          e.stopPropagation();
          if (isOpen) setIsOpen(false);
          else openMenu();
        }}
        className={`inline-flex items-center justify-center rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-800 text-neutral-600 dark:text-neutral-400 hover:bg-neutral-50 dark:hover:bg-neutral-700 hover:text-neutral-900 dark:hover:text-neutral-100 transition-colors ${buttonSizeClasses[size]}`}
        title="More actions"
      >
        <MoreVertical className={iconSizeClasses[size]} />
      </button>

      {/* Dropdown menu */}
      {isOpen && createPortal(
        <div
          ref={menuRef}
          role="group"
          aria-label="Actions"
          onKeyDown={handleMenuKeyDown}
          style={menuStyle}
          className="z-50 min-w-[160px] rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-800 shadow-lg"
        >
          <div className="py-1">
            {actions.filter(a => !a.hidden).map((action, index, filteredActions) => {
              const Icon = action.icon ? ICON_MAP[action.icon] : null;
              const isLast = index === filteredActions.length - 1;
              const hasDropdown = !isLast && action.dividerAfter;

              return (
                <div key={index}>
                  <button
                    disabled={action.disabled}
                    onClick={(e) => {
                      e.stopPropagation();
                      handleAction(action);
                    }}
                    className={`flex w-full items-center gap-3 px-4 py-2 text-sm transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${
                      action.variant === 'danger'
                        ? 'text-rose-600 dark:text-rose-400 hover:bg-rose-50 dark:hover:bg-rose-900/20'
                        : 'text-neutral-700 dark:text-neutral-300 hover:bg-neutral-100 dark:hover:bg-neutral-700'
                    }`}
                  >
                    {Icon && <Icon className="h-4 w-4" />}
                    <span>{action.label}</span>
                  </button>
                  {hasDropdown && (
                    <div className="my-1 border-t border-neutral-200 dark:border-neutral-700" />
                  )}
                </div>
              );
            })}
          </div>
        </div>,
        document.body,
      )}
    </div>
  );
}
