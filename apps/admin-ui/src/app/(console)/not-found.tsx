import { Notice, TextLink } from "@/components/ui";

export default function NotFound() {
  return (
    <Notice>
      Not found. <TextLink href="/">Back to the dashboard</TextLink>
    </Notice>
  );
}
