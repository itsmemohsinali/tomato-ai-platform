import { notFound } from "next/navigation";

import { Badge, Card, PageHeader, TextLink } from "@/components/ui";
import { ApiError, controlPlane } from "@/lib/api";
import { formatTime } from "@/lib/format";
import type { PromptDetail } from "@/lib/types";

import { LabelControls } from "./label-controls";
import { NewVersionForm } from "./new-version-form";

async function load(promptId: string): Promise<PromptDetail> {
  try {
    return await controlPlane<PromptDetail>(`/prompts/${encodeURIComponent(promptId)}`);
  } catch (error) {
    if (error instanceof ApiError && (error.status === 404 || error.status === 422)) {
      notFound();
    }
    throw error;
  }
}

export default async function PromptPage({ params }: PageProps<"/prompts/[promptId]">) {
  const { promptId } = await params;
  const prompt = await load(promptId);
  const newestFirst = [...prompt.versions].reverse();
  const latest = newestFirst[0];

  return (
    <>
      <PageHeader
        title={prompt.name}
        description={
          <>
            {prompt.description || "No description."}{" "}
            <TextLink href={`/prompts?team=${prompt.team_id}`}>All prompts of this team</TextLink>
          </>
        }
      />
      <div className="space-y-6">
        <Card title="Labels">
          <p className="mb-3 text-sm text-stone-500">
            Moving a label is a promote (or a rollback): the gateway serves the new version from the
            next request, with no deploy. Every move is in the audit log.
          </p>
          <LabelControls
            promptId={prompt.id}
            labels={prompt.labels}
            versions={prompt.versions.map((v) => v.version)}
          />
        </Card>
        {newestFirst.length > 0 && (
          <section aria-label="Versions side by side">
            <h2 className="mb-3 text-base font-semibold">Versions</h2>
            <div className="flex gap-4 overflow-x-auto pb-2">
              {newestFirst.map((version) => {
                const labels = Object.entries(prompt.labels).filter(
                  ([, number]) => number === version.version,
                );
                return (
                  <article
                    key={version.version}
                    className="w-[26rem] shrink-0 rounded-lg border border-stone-200 bg-white p-4 shadow-sm"
                  >
                    <header className="mb-3 flex flex-wrap items-center gap-2">
                      <h3 className="font-semibold">v{version.version}</h3>
                      {labels.map(([label]) => (
                        <Badge key={label} tone={label === "production" ? "accent" : "neutral"}>
                          {label}
                        </Badge>
                      ))}
                      <span className="ml-auto text-xs text-stone-500">
                        {formatTime(version.created_at)}
                      </span>
                    </header>
                    <div className="space-y-2">
                      {version.messages.map((message, index) => (
                        <div key={index} className="rounded-md bg-stone-50 p-2">
                          <div className="text-xs font-medium uppercase text-stone-500">
                            {message.role}
                          </div>
                          <p className="whitespace-pre-wrap text-sm">{message.content}</p>
                        </div>
                      ))}
                    </div>
                    <dl className="mt-3 grid grid-cols-2 gap-2 text-xs text-stone-600">
                      <div>
                        <dt className="text-stone-400">Temperature</dt>
                        <dd>{version.temperature ?? "caller's"}</dd>
                      </div>
                      <div>
                        <dt className="text-stone-400">Variables</dt>
                        <dd>
                          {Object.keys(
                            (version.variables_schema.properties as
                              Record<string, unknown> | undefined) ?? {},
                          ).join(", ") || "none"}
                        </dd>
                      </div>
                      <div>
                        <dt className="text-stone-400">Response format</dt>
                        <dd>
                          {version.response_format
                            ? String(version.response_format.type ?? "set")
                            : "none"}
                        </dd>
                      </div>
                      <div>
                        <dt className="text-stone-400">Hash</dt>
                        <dd className="font-mono">{version.content_hash.slice(0, 12)}</dd>
                      </div>
                    </dl>
                  </article>
                );
              })}
            </div>
          </section>
        )}
        <Card title="New version">
          <NewVersionForm promptId={prompt.id} latest={latest ?? null} />
        </Card>
      </div>
    </>
  );
}
