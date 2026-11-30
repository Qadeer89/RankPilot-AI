import type { ReactNode } from "react";
import styles from "./drafts.module.css";

// A deliberately small renderer for the Markdown the drafting agent writes (headings, lists, bold, links). It builds React nodes, never HTML
// strings, so draft text can not inject markup. Every [CONFIRM: ...] marker is highlighted so it cannot be missed.
const TOKEN = /(\[CONFIRM:[^\]]*\]|\*\*[^*]+\*\*|\[[^\]]+\]\([^)\s]+\))/g;

function inline(text: string, keyBase: string): ReactNode[] {
  return text.split(TOKEN).map((part, i) => {
    const key = `${keyBase}-${i}`;
    if (part.startsWith("[CONFIRM:")) return <mark key={key} className={styles.confirm}>{part}</mark>;
    if (part.startsWith("**") && part.endsWith("**")) return <strong key={key}>{part.slice(2, -2)}</strong>;
    const link = /^\[([^\]]+)\]\(([^)\s]+)\)$/.exec(part);
    if (link) {
      const safe = /^(https?:\/\/|\/)/.test(link[2]);
      return safe ? <a key={key} href={link[2]} target="_blank" rel="noreferrer noopener">{link[1]}</a> : <span key={key}>{link[1]}</span>;
    }
    return <span key={key}>{part}</span>;
  });
}

export default function Markdown({ text }: { text: string }) {
  const blocks: ReactNode[] = [];
  let list: { ordered: boolean; items: string[] } | null = null;
  const flush = () => {
    if (!list) return;
    const items = list.items.map((it, i) => <li key={i}>{inline(it, `li${blocks.length}-${i}`)}</li>);
    blocks.push(list.ordered ? <ol key={`b${blocks.length}`}>{items}</ol> : <ul key={`b${blocks.length}`}>{items}</ul>);
    list = null;
  };
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    const heading = /^(#{1,4})\s+(.*)$/.exec(line);
    const bullet = /^[-*]\s+(.*)$/.exec(line);
    const numbered = /^\d+\.\s+(.*)$/.exec(line);
    if (bullet || numbered) {
      const ordered = Boolean(numbered);
      if (!list || list.ordered !== ordered) { flush(); list = { ordered, items: [] }; }
      list.items.push((bullet ?? numbered)![1]);
      continue;
    }
    flush();
    if (!line) continue;
    if (heading) {
      const level = heading[1].length;
      const Tag = (level <= 2 ? "h3" : "h4") as "h3" | "h4";
      blocks.push(<Tag key={`b${blocks.length}`}>{inline(heading[2], `h${blocks.length}`)}</Tag>);
    } else {
      blocks.push(<p key={`b${blocks.length}`}>{inline(line, `p${blocks.length}`)}</p>);
    }
  }
  flush();
  return <>{blocks}</>;
}
