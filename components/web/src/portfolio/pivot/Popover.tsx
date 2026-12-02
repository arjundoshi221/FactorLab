import { useEffect, useId, useRef, useState, type ReactNode } from "react";

const FOCUSABLE = "button:not(:disabled), input:not(:disabled), select:not(:disabled), [href], [tabindex]:not([tabindex='-1'])";

/**
 * A button that opens an anchored panel. Focus moves into the panel and stays there
 * (Tab cycles); Escape or a click outside closes it and returns focus to the button.
 */
export function Popover({ label, button, className = "", panelClassName = "", align = "start", children, disabled = false }: {
  /** Accessible name of the button (and the panel). */
  label: string;
  button: ReactNode;
  className?: string;
  panelClassName?: string;
  align?: "start" | "end";
  disabled?: boolean;
  children: (close: () => void) => ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const id = useId();
  const close = (focus = true) => { setOpen(false); if (focus) trigger.current?.focus(); };

  useEffect(() => {
    if (!open) return;
    (panel.current?.querySelector<HTMLElement>("[data-autofocus]") ?? panel.current?.querySelector<HTMLElement>(FOCUSABLE))?.focus();
    const outside = (event: MouseEvent) => { if (!root.current?.contains(event.target as Node)) close(false); };
    document.addEventListener("mousedown", outside);
    return () => document.removeEventListener("mousedown", outside);
  }, [open]);

  return <div ref={root} className={`pv-pop ${className}`}>
    <button ref={trigger} type="button" className="pv-pop__trigger" aria-label={label} aria-haspopup="dialog" aria-expanded={open} aria-controls={open ? id : undefined}
      disabled={disabled} onClick={() => setOpen(!open)}>{button}</button>
    {open && <div ref={panel} id={id} role="dialog" aria-label={label} className={`pv-pop__panel pv-pop__panel--${align} ${panelClassName}`}
      onKeyDown={event => {
        if (event.key === "Escape") { event.stopPropagation(); close(); return; }
        if (event.key !== "Tab" || !panel.current) return;
        const items = [...panel.current.querySelectorAll<HTMLElement>(FOCUSABLE)];
        if (!items.length) return;
        const first = items[0], last = items[items.length - 1];
        if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
      }}>{children(() => close())}</div>}
  </div>;
}
