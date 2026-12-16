import { createCliAdapter } from "../shared/cli-adapter.ts";
import { COPILOT_HOST } from "./host.ts";

/** `copilot-cli`: native Copilot plugins from the local, pinned envelope (user scope only). */
export const copilotCliAdapter = createCliAdapter(COPILOT_HOST);
