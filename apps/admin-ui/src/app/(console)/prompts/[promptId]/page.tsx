import { notFound } from "next/navigation";

import {
  Badge,
  Card,
  Detail,
  DetailList,
  Mono,
  Muted,
  PageHeader,
  Section,
  Stack,
  TextLink,
  Well,
} from "@/components/ui";
import { ApiError, controlPlane } from "@/lib/api";
import { formatTime } from "@/lib/format";
import type { PromptDetail, PromptVersion } from "@/lib/types";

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

function VersionCard({
  version,
  labels,
}: {
  version: PromptVersion;
  labels: Record<string, number>;
}) {
  const ownLabels = Object.entries(labels).filter(([, number]) => number === version.version);
  const variables = Object.keys(
    (version.variables_schema.properties as Record<string, unknown> | undefined) ?? {},
  );
  return (
    <article className="w-[26rem] max-w-full shrink-0">
      <Card
        headingLevel="h3"
        title={
          <span className="flex flex-wrap items-center gap-2">
            v{version.version}
            {ownLabels.map(([label]) => (
              <Badge key={label} tone={label === "production" ? "accent" : "neutral"}>
                {label}
              </Badge>
            ))}
          </span>
        }
        actions={<span className="text-xs text-ink-muted">{formatTime(version.created_at)}</span>}
      >
        <div className="mb-3 space-y-2">
          {version.messages.map((message, index) => (
            <Well key={index} label={message.role}>
              <p className="break-words whitespace-pre-wrap">{message.content}</p>
            </Well>
          ))}
        </div>
        <DetailList>
          <Detail label="Temperature">{version.temperature ?? "caller's"}</Detail>
          <Detail label="Variables">{variables.join(", ") || "none"}</Detail>
          <Detail label="Response format">
            {version.response_format ? String(version.response_format.type ?? "set") : "none"}
          </Detail>
          <Detail label="Hash">
            <Mono>{version.content_hash.slice(0, 12)}</Mono>
          </Detail>
        </DetailList>
      </Card>
    </article>
  );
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
      <Stack>
        <Card title="Labels">
          <Stack>
            <Muted>
              Moving a label is a promote (or a rollback): the gateway serves the new version from
              the next request, with no deploy. Every move is in the audit log.
            </Muted>
            <LabelControls
              promptId={prompt.id}
              labels={prompt.labels}
              versions={prompt.versions.map((v) => v.version)}
            />
          </Stack>
        </Card>
        {newestFirst.length > 0 && (
          <Section title="Versions">
            <div className="flex items-start gap-3 overflow-x-auto pb-2">
              {newestFirst.map((version) => (
                <VersionCard key={version.version} version={version} labels={prompt.labels} />
              ))}
            </div>
          </Section>
        )}
        <Card title="New version">
          <NewVersionForm promptId={prompt.id} latest={latest ?? null} />
        </Card>
      </Stack>
    </>
  );
}
