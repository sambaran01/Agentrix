import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "@/lib/api";
import "@/styles/command-palette.css";

interface PaletteCommand {
  label: string;
  to: string;
  section: string;
}

interface CommandPaletteProps {
  commands: readonly PaletteCommand[];
  onClose: () => void;
  onNavigate: (path: string) => void;
}

interface PaletteItem {
  id: string;
  label: string;
  detail: string;
  path: string;
}

export function CommandPalette({ commands, onClose, onNavigate }: CommandPaletteProps) {
  const [query, setQuery] = useState("");
  const [searchTerm, setSearchTerm] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const dialogRef = useRef<HTMLElement>(null);

  useEffect(() => {
    inputRef.current?.focus();
  }, []);

  useEffect(() => {
    const timer = window.setTimeout(() => setSearchTerm(query.trim()), 180);
    return () => window.clearTimeout(timer);
  }, [query]);

  const workflowSearch = useQuery({
    queryKey: ["command-palette-workflows", searchTerm],
    queryFn: ({ signal }) => api.listConsoleWorkflows({ windowSeconds: 2_592_000, limit: 100 }, signal),
    enabled: searchTerm.length > 0 && !/^[0-9a-f-]{36}$/i.test(searchTerm),
    staleTime: 60_000,
    refetchOnWindowFocus: false,
    retry: false,
  });

  const items = useMemo<PaletteItem[]>(() => {
    const needle = query.trim().toLocaleLowerCase();
    const routeItems = commands
      .filter((item) => !needle || `${item.label} ${item.section} ${item.to}`.toLocaleLowerCase().includes(needle))
      .slice(0, 8)
      .map((item) => ({ id: `route:${item.to}`, label: item.label, detail: item.section, path: item.to }));
    const workflowItems = (workflowSearch.data?.items ?? [])
      .filter((item) => item.name.toLocaleLowerCase().includes(needle) || item.id.toLocaleLowerCase().includes(needle))
      .slice(0, 5)
      .map((item) => ({ id: `workflow:${item.id}`, label: item.name, detail: `${item.status} · ${item.id}`, path: `/workflows/${encodeURIComponent(item.id)}` }));
    if (/^[0-9a-f-]{36}$/i.test(query.trim())) {
      workflowItems.unshift({ id: `workflow:${query.trim()}`, label: "Open workflow by ID", detail: query.trim(), path: `/workflows/${encodeURIComponent(query.trim())}` });
    }
    return [...routeItems, ...workflowItems].slice(0, 12);
  }, [commands, query, workflowSearch.data]);

  function choose(item: PaletteItem | undefined) {
    if (!item) return;
    onNavigate(item.path);
    onClose();
  }

  return (
    <div className="command-palette-backdrop" onMouseDown={(event) => {
      if (event.target === event.currentTarget) onClose();
    }}>
      <section
        ref={dialogRef}
        className="command-palette"
        role="dialog"
        aria-modal="true"
        aria-labelledby="command-palette-title"
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            event.preventDefault();
            onClose();
          } else if (event.key === "Tab") {
            const controls = dialogRef.current?.querySelectorAll<HTMLElement>("input:not(:disabled), button:not(:disabled)");
            if (!controls?.length) return;
            const first = controls[0];
            const last = controls[controls.length - 1];
            if (event.shiftKey && document.activeElement === first) {
              event.preventDefault();
              last?.focus();
            } else if (!event.shiftKey && document.activeElement === last) {
              event.preventDefault();
              first?.focus();
            }
          }
        }}
      >
        <h2 className="sr-only" id="command-palette-title">Navigate Agentrix</h2>
        <label className="sr-only" htmlFor="command-palette-search">Search pages and recent workflows</label>
        <input
          id="command-palette-search"
          ref={inputRef}
          type="search"
          autoComplete="off"
          placeholder="Search pages and recent workflows…"
          value={query}
          aria-controls="command-palette-options"
          aria-activedescendant={items[activeIndex] ? `command-option-${activeIndex}` : undefined}
          onChange={(event) => {
            setQuery(event.target.value);
            setActiveIndex(0);
          }}
          onKeyDown={(event) => {
            if (event.key === "ArrowDown") {
              event.preventDefault();
              setActiveIndex((index) => Math.min(items.length - 1, index + 1));
            } else if (event.key === "ArrowUp") {
              event.preventDefault();
              setActiveIndex((index) => Math.max(0, index - 1));
            } else if (event.key === "Enter") {
              event.preventDefault();
              choose(items[activeIndex]);
            }
          }}
        />
        <button type="button" className="command-palette__close" onClick={onClose} aria-label="Close command palette">Esc</button>
        <div id="command-palette-options" className="command-palette__options" role="listbox" aria-label="Navigation results">
          {items.map((item, index) => (
            <button
              id={`command-option-${index}`}
              key={item.id}
              type="button"
              role="option"
              aria-selected={index === activeIndex}
              className={index === activeIndex ? "command-palette__option is-active" : "command-palette__option"}
              onMouseEnter={() => setActiveIndex(index)}
              onClick={() => choose(item)}
            >
              <span>{item.label}</span><small>{item.detail}</small>
            </button>
          ))}
          {items.length === 0 && !workflowSearch.isPending && (
            <p className="command-palette__empty" role="status">
              {workflowSearch.isError ? "Workflow search is unavailable. Installed pages remain available when the search is cleared." : "No matching pages or workflows."}
            </p>
          )}
          {workflowSearch.isPending && searchTerm && <p className="command-palette__empty" role="status">Searching the latest 100 workflows…</p>}
        </div>
        <p className="command-palette__hint"><kbd>↑</kbd><kbd>↓</kbd> to move <kbd>Enter</kbd> to open <kbd>Esc</kbd> to close</p>
      </section>
    </div>
  );
}
