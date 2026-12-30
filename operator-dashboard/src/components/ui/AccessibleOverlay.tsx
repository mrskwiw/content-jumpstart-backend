import * as React from 'react';
import * as DialogPrimitive from '@radix-ui/react-dialog';

/** Props for {@link AccessibleOverlay}. */
export interface AccessibleOverlayProps {
  /** Whether the overlay is shown. Nothing is rendered while false. */
  open: boolean;
  /** Called when the user asks to dismiss (Escape key). */
  onClose: () => void;
  /**
   * Accessible name for the dialog, rendered as a visually hidden label. Omit it
   * only when a descendant renders {@link OverlayTitle} itself.
   */
  title?: string;
  /** Classes for the full-screen wrapper (position, backdrop, layout). */
  className?: string;
  /** Click handler for the wrapper (used by callers for click-the-backdrop-to-close). */
  onClick?: React.MouseEventHandler<HTMLDivElement>;
  /**
   * Asked on close whether focus should go back to the element that had it when
   * the overlay opened (default: always). Return false when the close moved the
   * user elsewhere, e.g. a navigation link whose route change focuses the page.
   */
  shouldReturnFocus?: () => boolean;
  children: React.ReactNode;
}

const OverlayContext = React.createContext(false);

/**
 * Title element that names the surrounding {@link AccessibleOverlay}
 * (`aria-labelledby`). Falls back to a plain heading when rendered outside one.
 *
 * @param props - Heading props
 * @returns An h2 wired to the dialog's accessible name
 */
export function OverlayTitle(props: React.HTMLAttributes<HTMLHeadingElement>) {
  const inOverlay = React.useContext(OverlayContext);
  return inOverlay ? <DialogPrimitive.Title {...props} /> : <h2 {...props} />;
}

/**
 * The one shared accessible modal/drawer primitive (Bug #305).
 *
 * Built on Radix Dialog so every consumer gets, for free: `role="dialog"` +
 * `aria-modal`, focus moved inside on open, a Tab focus trap, Escape to close and
 * focus returned to the previously focused element on close. Callers keep their
 * own layout (centred modal or side drawer) as children; the wrapper only
 * supplies the dialog semantics and behaviour.
 *
 * Rendered inline (no portal) so it keeps the DOM position the hand-rolled
 * overlays it replaces had.
 *
 * @param props - Open state, close callback, accessible title and layout classes
 * @returns The dialog wrapper, or null while closed
 */
export function AccessibleOverlay({
  open,
  onClose,
  title,
  className = 'fixed inset-0 z-50',
  onClick,
  shouldReturnFocus,
  children,
}: AccessibleOverlayProps) {
  // Radix only restores focus to a <Trigger>, which these overlays don't have (they
  // are opened from arbitrary buttons / row actions). Remember what had focus when the
  // overlay opens: a layout effect runs before Radix's passive focus-in effect.
  const returnFocusRef = React.useRef<HTMLElement | null>(null);
  React.useLayoutEffect(() => {
    if (open && document.activeElement instanceof HTMLElement) {
      returnFocusRef.current = document.activeElement;
    }
  }, [open]);

  const handleCloseAutoFocus = (event: Event) => {
    event.preventDefault();
    const target = returnFocusRef.current;
    returnFocusRef.current = null;
    if (shouldReturnFocus && !shouldReturnFocus()) return;
    if (target && target.isConnected) target.focus();
  };

  return (
    <DialogPrimitive.Root open={open} onOpenChange={(next) => !next && onClose()}>
      <DialogPrimitive.Content
        onCloseAutoFocus={handleCloseAutoFocus}
        className={`${className} outline-none`}
        onClick={onClick}
        aria-describedby={undefined}
        aria-modal="true"
      >
        {title && (
          <DialogPrimitive.Title asChild>
            <span className="sr-only">{title}</span>
          </DialogPrimitive.Title>
        )}
        <OverlayContext.Provider value>{children}</OverlayContext.Provider>
      </DialogPrimitive.Content>
    </DialogPrimitive.Root>
  );
}
