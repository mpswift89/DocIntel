import { useEffect, useState } from "react";
import { get } from "./api";
import { Chat } from "./tabs/Chat";
import { Evals } from "./tabs/Evals";
import { FineTuning } from "./tabs/FineTuning";
import { PromptLab } from "./tabs/PromptLab";
import { Rag } from "./tabs/Rag";
import type { ConfigResponse, Health, PromptCatalog } from "./types";
import { ErrorNote, Tag, useAction } from "./ui";

const TABS = [
  ["chat", "Chat & trace"],
  ["rag", "RAG debugger"],
  ["prompts", "Prompt A/B"],
  ["evals", "Evals"],
  ["finetuning", "Fine-tuning"],
] as const;
type TabId = (typeof TABS)[number][0];

const fromHash = (): TabId => TABS.find(([id]) => `#${id}` === location.hash)?.[0] ?? "chat";

const loadBasics = async () => {
  const [health, config, catalog] = await Promise.all([get<Health>("/health"), get<ConfigResponse>("/config"), get<PromptCatalog>("/prompts")]);
  return { health, config, catalog };
};

export function App() {
  const [tab, setTab] = useState<TabId>(fromHash);
  // Tabs stay mounted once visited, so switching never loses a conversation or a result.
  const [visited, setVisited] = useState<ReadonlySet<TabId>>(() => new Set([fromHash()]));
  const { data, error, busy, run } = useAction(loadBasics);
  useEffect(() => void run(), [run]);
  useEffect(() => {
    const onHash = () => {
      setTab(fromHash());
      setVisited((all) => new Set(all).add(fromHash()));
    };
    addEventListener("hashchange", onHash);
    return () => removeEventListener("hashchange", onHash);
  }, []);

  return (
    <>
      <header className="top">
        <h1>llm-round2-lab</h1>
        <nav aria-label="Tools">
          {TABS.map(([id, title]) => (
            <a key={id} href={`#${id}`} aria-current={tab === id ? "page" : undefined}>
              {title}
            </a>
          ))}
        </nav>
        {data && (
          <span className="tags">
            <Tag>
              {data.health.provider}: {data.health.model}
            </Tag>
            <Tag tone={data.health.index === "fresh" ? "good" : "warn"}>
              {data.health.index === "fresh" ? "index fresh" : `index ${data.health.index}: run make ingest`}
            </Tag>
          </span>
        )}
      </header>
      <main>
        {!data && busy && <p className="empty">Connecting to the API…</p>}
        {!data && error && (
          <div className="empty">
            <ErrorNote message={error} />
            <button onClick={() => void run()}>Try again</button>
          </div>
        )}
        {data &&
          TABS.filter(([id]) => visited.has(id)).map(([id]) => (
            <div key={id} hidden={id !== tab}>
              {id === "chat" && <Chat settings={data.config.settings} catalog={data.catalog} />}
              {id === "rag" && <Rag settings={data.config.settings} docTypes={data.config.doc_types} />}
              {id === "prompts" && <PromptLab catalog={data.catalog} />}
              {id === "evals" && <Evals settings={data.config.settings} catalog={data.catalog} />}
              {id === "finetuning" && <FineTuning />}
            </div>
          ))}
      </main>
    </>
  );
}
