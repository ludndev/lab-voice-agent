import type { Metadata } from "next";
import { ChannelsPage } from "@/components/channels-page";

export const metadata: Metadata = { title: "Canaux · Administration · Voice lab" };

export default function Page() {
  return <ChannelsPage />;
}
