import type { Metadata } from "next";
import { AgentPage } from "@/components/agent-page";

export const metadata: Metadata = { title: "Agent · Administration · Voice lab" };

export default function Page() {
  return <AgentPage />;
}
