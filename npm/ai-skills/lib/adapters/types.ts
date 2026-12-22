/**
 * Destination adapter contract (ADR 0010).
 *
 * An adapter turns a kept set into an inspectable plan of reversible
 * operations for one host. Core install code talks only to this contract and
 * the registry; host knowledge lives in the adapter and host definitions under
 * `lib/adapters/<host>/`.
 */

/** Adapter identifiers registered by the gateway. */
export type AdapterId =
  | "codex-cli"
  | "claude-cli"
  | "copilot-cli"
  | "cursor-drop"
  | "skill-explode";

/** Host identifier; validated against the registered host definitions. */
export type HostId = string;

/** Every capability role (ADR 0009). */
export const ROLES = [
  "skill",
  "instruction",
  "specialist",
  "workflow",
  "lifecycle",
  "integration",
] as const;

/** Capability role (ADR 0009). */
export type Role = (typeof ROLES)[number];

/** Every delivery mode (ADR 0010), in display order. */
export const MODES = ["native-plugin", "user-explode", "repo-materialize"] as const;

/**
 * Delivery mode: a generated plugin through the host's plugin route, files in
 * the host's user directories, or files materialized into a repository.
 */
export type Mode = (typeof MODES)[number];

/** Every install scope, in display order. */
export const SCOPES = ["user", "project"] as const;

/** Install scope: the user's home or one project (repository). */
export type Scope = (typeof SCOPES)[number];

/**
 * Key of one scope's machine-local state (receipt directory and legacy lock).
 * It is the persisted spelling of `Scope`: `user` is stored as `global`.
 */
export type StateScope = "global" | "project";

/** Parity cell state (ADR 0009). */
export type CellState =
  | "supported"
  | "partial"
  | "unverified"
  | "platform-unavailable"
  | "policy-blocked"
  | "source-unportable"
  | "adapter-missing";

/** What an adapter can promise when a later step fails. */
export type RecoveryGuarantee = "reversible" | "compensating" | "irreversible";

/** Every operation kind a plan may contain. */
export const OP_KINDS = ["mkdir", "write-file", "symlink", "remove-owned", "host-exec"] as const;

/** Operation kind. */
export type OpKind = (typeof OP_KINDS)[number];

/** Create a directory (and missing parents) inside a declared root. */
export interface MkdirOp {
  kind: "mkdir";
  path: string;
}

/** Write a file's bytes inside a declared root, replacing any previous file. */
export interface WriteFileOp {
  config?: import("./config.ts").ConfigUndo;
  kind: "write-file";
  path: string;
  content: Uint8Array;
  /** sha256 of `content`, hex. */
  hash: string;
  /** Permission bits to apply after the write (copied from the source). */
  mode?: number;
  /**
   * Edit of a shared file the gateway never owns (a git exclude block or a
   * marker block). It is journaled with its preimage like any write, but the
   * receipt does not record the file as owned.
   */
  shared?: true;
  /**
   * A shared edit inside the project (a marker block): it is still checked
   * against the project base. The exclude file, resolved separately, is not.
   */
  confined?: true;
  /**
   * Hash the file must still have when the write runs (`null`: absent). Set
   * on shared edits computed from an earlier read, so a concurrent edit by
   * the user fails the write instead of being overwritten.
   */
  expectHash?: string | null;
}

/** Create a symlink inside a declared root. */
export interface SymlinkOp {
  kind: "symlink";
  path: string;
  target: string;
}

/**
 * Remove a path the gateway owns. The executor refuses when the current
 * owned hash (see `ownedPathHash`) differs from `expectHash`.
 */
export interface RemoveOwnedOp {
  config?: import("./config.ts").ConfigUndo;
  kind: "remove-owned";
  path: string;
  expectHash: string;
}

/**
 * Run a host CLI. `compensate` undoes the effect; `compensate: null` marks the
 * effect irreversible, and the matching `HostExecStep` (named by `step`) must
 * carry the `irreversible` disclosure.
 */
export interface HostExecOp {
  kind: "host-exec";
  /** Declared host-exec step this op instantiates (see `HostExecStep`). */
  step: string;
  argv: string[];
  compensate: string[] | null;
  /**
   * Real directory the command (and its compensation) runs in: the recorded
   * project root of a project-scoped host registration (#584). Absent: the
   * command does not depend on its working directory.
   */
  cwd?: string;
  /** `dev:ino` of `cwd` when it was validated; checked again before each spawn. */
  cwdIdentity?: string;
  /** Treat "already present" output as success that needs no compensation. */
  tolerateAlreadyPresent?: boolean;
  /** Treat "already absent" output as success (unregistering steps). */
  tolerateAlreadyAbsent?: boolean;
}

/** One operation in an adapter plan. */
export type Op = MkdirOp | WriteFileOp | SymlinkOp | RemoveOwnedOp | HostExecOp;

/**
 * A host-exec step an adapter may emit, declared up front so the registry can
 * reject uncompensated effects that are not disclosed as irreversible.
 */
export interface HostExecStep {
  id: string;
  compensated: boolean;
  /** Required when `compensated` is false: what remains after recovery. */
  irreversible?: string;
}

/** A host CLI plugin registration a CLI-native plan makes (#584). */
export interface CliRegistration {
  /** Scope the host registers the plugin at. */
  hostScope: Scope;
  /** Marketplace name the plugin is installed from (`<plugin>@<marketplace>`). */
  marketplace: string;
  /** `sha256:<hex>` of the rendered plugin content the marketplace serves. */
  digest: string;
  /** Real project root the host commands run in (project host scope only). */
  projectRoot?: string;
}

/** A behavior that differs from the contract, recorded as data (#584 fixes). */
export interface Deviation {
  id: string;
  detail: string;
  issue: string;
}

/** Support request: one host × role × mode × scope cell. */
export interface SupportRequest {
  host: HostId;
  role: Role;
  mode: Mode;
  scope: Scope;
  /** Whether a locally rendered, filtered artifact is available to install from. */
  localSource: boolean;
}

/** Support report for one cell (ADR 0009 vocabulary). */
export interface SupportReport {
  adapter: AdapterId;
  host: HostId;
  role: Role;
  mode: Mode;
  scope: Scope;
  /** Whether this adapter can plan the request at all. */
  route: "available" | "unavailable";
  /** Parity claim. Never upgraded without evidence. */
  state: CellState;
  lostFields: string[];
  deviations: Deviation[];
  reason: string | null;
  /**
   * Native routes: every scope the host route was probed at, whether it is
   * supported, and the evidence records that decide it (#584).
   */
  scopes?: ScopeEvidence[];
}

/** One scope of a native route, with the evidence that decides its support. */
export interface ScopeEvidence {
  scope: Scope;
  supported: boolean;
  /** Repository paths of the evidence records (or the issue that states the host fact). */
  evidence: readonly string[];
}

/** Semantic field a projection can lose (ADR 0009). */
export type SemanticField = "invocation" | "activation" | "permissions" | "scope";

/** Every semantic field, in display order. */
export const SEMANTIC_FIELDS: readonly SemanticField[] = [
  "invocation",
  "activation",
  "permissions",
  "scope",
];

/**
 * One field a projection delivers differently from its source. A widening
 * loss lets the capability act in more situations than its author allowed;
 * a narrowing loss lets it act in fewer.
 */
export interface SemanticLoss {
  field: SemanticField;
  from: string;
  to: string;
  effect: "widening" | "narrowing";
}

/**
 * A persisted `overrides.projection` answer: the consumer accepts that one
 * capability loses one field. Nothing else authorizes a widening loss.
 */
export interface ProjectionAcceptance {
  /** Bare capability ID or qualified `<publisher>/<package>:<role>/<id>`. */
  capability: string;
  field: SemanticField;
}

/** What projecting one capability to one host cost, recorded in the receipt. */
export interface ProjectionRecord {
  /** Qualified capability ID. */
  capability: string;
  /** Package (plugin) ID that delivered it. */
  owner: string;
  host: HostId;
  role: Role;
  id: string;
  mode: Mode;
  scope: Scope;
  /** `partial` whenever any field was lost. */
  state: "supported" | "partial";
  /** Widening losses an `overrides.projection` entry accepted. */
  accepted: SemanticLoss[];
  /** Narrowing losses, allowed and reported. */
  narrowed: SemanticLoss[];
}

/** One skill in the kept set, with its local source directory. */
export interface KeptSkill {
  name: string;
  source: string;
}

/**
 * One kept capability of any role, with its local source (a directory or a
 * single file). `id` is stable across renames; `name` names the destination.
 */
export interface KeptItem {
  role: Role;
  id: string;
  name: string;
  source: string;
  /** Source dialect from the artifact index; the role's default when absent. */
  dialect?: string;
  /** Full artifact index, checked by evaluateTrust before projecting a config. */
  index?: unknown;
}

/** Filtered capabilities this install delivers (first-party or baked vendor). */
export interface KeptSet {
  pluginId: string;
  version: string;
  description: string;
  skills: KeptSkill[];
  /**
   * Kept capabilities of roles other than `skill`. Omitted means the role
   * inventory is unavailable (an update that cannot reload it): installed
   * role entries are then left exactly as they are. An empty list is a
   * complete inventory with nothing kept, so installed entries retire.
   */
  items?: KeptItem[];
  /** Publisher ID, for qualified capability IDs (`<publisher>/<package>:<role>/<id>`). */
  publisher?: string;
}

/** A persisted consumer answer to a destination collision (ADR 0005). */
export interface CollisionRule {
  capability: string;
  action: "keep" | "rename" | "skip";
  /** Destination name for `rename`. */
  name?: string;
}

/** Repository a project-scope plan delivers into, read before planning. */
export interface RepoContext {
  /** Work tree root (`git rev-parse --show-toplevel`). */
  top: string;
  /** Exclude file (`git rev-parse --git-path info/exclude`), absolute. */
  excludePath: string;
  /** Tracked paths (`git ls-files -z`), POSIX and relative to `top`. */
  tracked: ReadonlySet<string>;
  /** Repository output policy (`policy.repoMaterialize` in its `ai-skills.yaml`). */
  output: "excluded" | "committed";
  /** Persisted collision answers (`overrides.collisions` in its `ai-skills.yaml`). */
  collisions: CollisionRule[];
  /** Accepted semantic losses (`overrides.projection` in its `ai-skills.yaml`). */
  projection?: ProjectionAcceptance[];
  /**
   * Roots of every work tree that shares `excludePath` (`git worktree list`),
   * this one included: a pattern stays while any of them still needs it.
   */
  worktrees: string[];
}

/** A managed marker block a plan writes into a shared single file. */
export interface MarkerBlockEdit {
  /** Absolute path of the shared file. */
  path: string;
  /** Block key: the package ID. */
  key: string;
  /** Block body, or null to remove the block. */
  body: string | null;
  /** Hash the receipt recorded for an existing block (`null`: none recorded). */
  expected: string | null;
  /**
   * The gateway created the shared file for this block: once no block is
   * left and the file is empty, the file (and its exclude entry) goes too.
   */
  created?: boolean;
}

/** Read-only filesystem view handed to `plan()`. It has no write methods. */
export interface ReadOnlyFs {
  lstat(path: string): Promise<FsStat>;
  stat(path: string): Promise<FsStat>;
  readdir(path: string): Promise<FsEntry[]>;
  readFile(path: string): Promise<Uint8Array>;
  readlink(path: string): Promise<string>;
  realpath(path: string): Promise<string>;
}

/** Subset of `fs.Stats` adapters read. */
export interface FsStat {
  isFile(): boolean;
  isDirectory(): boolean;
  isSymbolicLink(): boolean;
  /** Present on real stats; read-only test views may omit it. */
  mode?: number;
  /** Device and inode: physical identity on real stats (absent in test views). */
  dev?: number;
  ino?: number;
}

/** Subset of `fs.Dirent` adapters read. */
export interface FsEntry extends FsStat {
  name: string;
}

/** Everything `plan()` may read. */
export interface PlanInput {
  host: HostId;
  role: Role;
  mode: Mode;
  scope: Scope;
  kept: KeptSet;
  /**
   * `vars` overrides `process.env` for host configuration a cell depends on
   * (tests inject it).
   */
  env: { home: string; cwd: string; vars?: Readonly<Record<string, string | undefined>> };
  fs: ReadOnlyFs;
  /** Skill names this lock already owns for the host (owned replace). */
  owned: string[];
  /** Adapter-specific knobs that do not change the interface. */
  options?: {
    policy?: import("../policy/merge.ts").Policy;
    claims?: import("./config.ts").Claim[];
    configRules?: unknown[];
    copy?: boolean;
    destRoots?: string[];
    /** Tree drop: this lock already owns the destination. */
    replace?: boolean;
    retainStoreSkills?: string[];
    storeRoot?: string;
    /**
     * `repo-materialize`: the repository read before planning, or null when
     * the project is not a git work tree (there is no index to hide output from).
     */
    repo?: RepoContext | null;
    /**
     * Installed hash per absolute path the scope's receipt owns. Committed
     * output may rewrite these; an owned destination is replaced only while
     * it still matches them.
     */
    ownedHashes?: Record<string, string>;
    /**
     * Owning package per absolute path the scope's receipt owns. A converted
     * role entry is replaced or retired only when this package owns it.
     */
    ownerOf?: Record<string, string>;
    /**
     * Receipt keys (`markerConfigKey()`) of marker blocks whose shared file
     * the gateway created.
     */
    createdShared?: string[];
    /**
     * Store skill directories some record in this scope links to; any other
     * existing store directory is unowned content, never replaced.
     */
    storeSkills?: string[];
    /** Destination aliases from the receipt, keyed by `aliasKey()`. */
    aliases?: Record<string, string>;
    /**
     * Project scope: the root the caller's state session validated, with the
     * identity it pinned. Host commands run only there (#584).
     */
    projectRoot?: { cwd: string; identity: string };
    /**
     * Argv of the host registrations the scope's receipt records, so an
     * "already exists" answer can be matched to a registration the gateway
     * made itself.
     */
    registrations?: string[][];
    /** Shared single files may receive a managed marker block. */
    allowMarkerBlock?: boolean;
    /**
     * Marker blocks the receipt owns, by `markerConfigKey()` with their
     * recorded hash: earlier consent is replayed and the hash is verified.
     */
    markerBlocks?: Record<string, string>;
    /**
     * Accepted semantic losses. Projection is strict: a widening loss without
     * a matching entry rejects the plan.
     */
    projection?: ProjectionAcceptance[];
  };
}

/** A composed, inspectable plan. */
export interface AdapterPlan {
  configs?: { file: string; claims: import("./config.ts").Claim[] }[];
  adapter: AdapterId;
  host: HostId;
  role: Role;
  mode: Mode;
  scope: Scope;
  pluginId: string;
  recovery: RecoveryGuarantee;
  /** Every path op must resolve inside one of these. */
  roots: string[];
  ops: Op[];
  support: SupportReport;
  /** Informational lines (skipped identical dests and similar). */
  notes: string[];
  /**
   * Files this plan makes the gateway own once applied, relative to `root`,
   * with the hashes it installs (symlinks as `sha256("symlink:" + target)`).
   * Tree adapters set it; receipts and plugin records are built from it
   * before anything is applied, so an interrupted install can roll forward.
   */
  owns?: { root: string; files: Record<string, string> };
  /**
   * `repo-materialize`: the trusted project directory. Every directory from
   * it through each op's parent (host and store roots included) must be a
   * real directory, checked before planning and again when each op applies.
   */
  base?: string;
  /** Destination aliases this plan establishes, keyed by `aliasKey()`. */
  aliases?: Record<string, string>;
  /**
   * CLI routes: the host registration this plan makes. The install record
   * keeps it so remove and rollback act on the same registration (#584).
   */
  registration?: CliRegistration;
  /** Semantic losses this plan delivers (accepted or narrowing), for the receipt. */
  projections?: ProjectionRecord[];
  /**
   * Roles whose complete inventory this plan judged for its package and host:
   * their earlier receipt records are replaced by `projections`. Omitted, it
   * is the plan's own role. A role whose inventory was unavailable keeps its
   * records.
   */
  inventory?: Role[];
  /**
   * Repository edits shared by every plan of one transaction, merged into one
   * op per file by `finalizeRepoPlans` (`repo-materialize` only).
   */
  materialize?: {
    repo: RepoContext | null;
    /** Exclude patterns for the paths this plan creates, relative to the work tree. */
    excludes: string[];
    /**
     * Committed output: patterns naming the paths this plan writes, which an
     * earlier excluded install may still hide and must stop hiding.
     */
    released?: string[];
    blocks: MarkerBlockEdit[];
  };
}

/** Environment for `verify()`. */
export interface VerifyEnv {
  fs: ReadOnlyFs;
}

/** Post-apply verification. */
export interface VerifyResult {
  ok: boolean;
  problems: string[];
  /** Effects verify cannot observe (host registries). */
  unverified: string[];
}

/**
 * Host definition: the host table entries that used to live in core
 * (`AGENT_SKILL_PATHS`, `KNOWN_AGENTS`, `CLI_BY_AGENT`, projector defaults).
 */
export interface HostDefinition {
  id: HostId;
  /** Interactive label. */
  label: string;
  /** Skills directory, relative to home (user scope) or the project (project scope). */
  skillDir: string;
  /** Delivery mode used when neither the lock, the profile nor doctor decides. */
  defaultMode: Mode;
  /** Engine-only JSON probe. A capability observation cannot authorize a legacy install. */
  engineProbe?: { binary: string; args: string[]; list: string };
  /** Native route available to the legacy gateway. */
  native: NativeRoute | null;
}

/**
 * Support for one scope of a host's native route, decided by recorded host
 * evidence (#563) and never by the presence of a directory (#584).
 */
export type NativeScopeSupport =
  | { supported: true; evidence: readonly string[] }
  | {
      supported: false;
      evidence: readonly string[];
      /** Parity state the evidence records for this scope. */
      state: CellState;
      /** Why the host route cannot serve this scope. */
      reason: string;
      /** Mode to use at this scope instead. */
      alternative: Mode;
      /** Evidence that the alternative works at this scope, when recorded. */
      alternativeEvidence?: readonly string[];
    };

/** Native support per scope. */
export type NativeScopes = Readonly<Record<Scope, NativeScopeSupport>>;

/** How a host receives a native plugin. */
export type NativeRoute =
  | {
      kind: "cli";
      adapter: AdapterId;
      /** Host CLI binary. */
      binary: string;
      /**
       * Whether `plugin marketplace add`, `plugin install` and `plugin
       * uninstall` take `--scope user|project` (Claude Code does, #563).
       */
      scopeFlag: boolean;
      /**
       * Marketplace name of the user-scope envelope, kept for hosts whose
       * earlier installs registered it. Without one, every envelope gets a
       * name derived from its directory, so an existing registration of the
       * same name can only be that directory (#584).
       */
      userMarketplace?: string;
      scopes: NativeScopes;
    }
  | {
      kind: "tree";
      adapter: AdapterId;
      /** Local plugins directory, relative to home (global) or cwd (project). */
      pluginsDir: string;
      /** Binary whose `--version` keys the doctor cache. */
      versionBinary: string;
      scopes: NativeScopes;
    };

/** Separately sourced host restrictions. */
export interface PolicyMarkers {
  names: string[];
  removes: Mode[];
  source: string;
  version: string;
}

/** The adapter contract. */
export interface DestinationAdapter {
  /** Independent observations can veto delivery but never grant it. */
  detectPolicyMarkers?(env: Record<string, string | undefined>): PolicyMarkers;
  readonly id: AdapterId;
  readonly hosts: readonly HostId[];
  /** Delivery modes this adapter plans; `support()` decides each cell. */
  readonly modes: readonly Mode[];
  /** Op kinds `plan()` may emit. */
  readonly opKinds: readonly OpKind[];
  /** Declared host-exec steps; required when `opKinds` has `host-exec`. */
  readonly hostExec: readonly HostExecStep[];
  readonly recovery: RecoveryGuarantee;
  support(request: SupportRequest): SupportReport;
  /** Pure: reads through `input.fs` only, never writes or executes. */
  plan(input: PlanInput): Promise<AdapterPlan>;
  verify(plan: AdapterPlan, env: VerifyEnv): Promise<VerifyResult>;
}
