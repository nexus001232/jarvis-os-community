import { forward } from "../../../lib/gateway";

export const dynamic = "force-dynamic";
type Context = { params: Promise<{ segments: string[] }> };

async function handler(request: Request, { params }: Context) {
  return forward(request, (await params).segments);
}

export { handler as GET, handler as POST };
