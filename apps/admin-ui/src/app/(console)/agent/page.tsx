import { Notice, PageHeader } from "@/components/ui";
import { ApiError, agent } from "@/lib/api";
import type { Customer } from "@/lib/types";

import { Chat } from "./chat";

async function customers(): Promise<Customer[] | null> {
  try {
    return (await agent<{ customers: Customer[] }>("/customers")).customers;
  } catch (error) {
    if (error instanceof ApiError || error instanceof TypeError) {
      return null;
    }
    throw error;
  }
}

export default async function AgentPage() {
  const list = await customers();
  return (
    <>
      <PageHeader
        title="Agent chat"
        description="Talk to the refund agent as a demo customer. Every LLM call goes through the gateway and is traced."
      />
      {list === null ? (
        <Notice tone="warning">The refund agent is not reachable (TOMATO_AGENT_URL).</Notice>
      ) : (
        <Chat customers={list} />
      )}
    </>
  );
}
