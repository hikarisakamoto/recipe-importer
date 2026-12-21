<!--
Authoritative project requirements. Supplied by the project owner at the start of the first agent session
(2026-11-27) and stored verbatim below. Edit this file when requirements change; do not copy it into other files.
Tasks and progress live in Beads, architecture in docs/ARCHITECTURE.md, decisions in docs/decisions/.
-->

# Project — Local YouTube Recipe Library

## 1. Objective

Build a fully self-hosted application that transforms YouTube cooking videos into an organized, searchable recipe library.

The application must extract:

- Recipe title and description.
- Ingredients, quantities and units.
- Ordered cooking instructions.
- Video timestamps associated with cooking steps.
- Pictures of the finished dish.
- Optional pictures illustrating important cooking steps.
- Tags and categories.
- Original video URL and source attribution.
- Preparation time, cooking time and servings, when available.

The resulting recipes must be accessible through a responsive web application from any device on my local network.

The primary architectural goals, in order of importance, are:

1. Simplicity.
2. Maintainability.
3. Resource efficiency.
4. Extraction accuracy.
5. Continuity across different development agents.
6. Extensibility when genuinely necessary.

Do not overengineer this project.

## 2. Existing infrastructure

### HomeLab

- Operating system: Ubuntu Server, fresh installation.
- CPU: AMD Ryzen 5 2500U.
- RAM: 8 GB.
- Storage: 1 TB SATA SSD.
- GPU: NVIDIA GTX 1050 Mobile.
- Responsible for hosting the recipe library and persistent storage.
- Intended to remain online continuously.

### Main computer

- Operating system: Linux.
- GPU: AMD Radeon RX 9070 XT.
- VRAM: 16 GB.
- RAM: 64 GB.
- Existing inference runtime: Ollama.
- An existing Gemma model is installed, but its exact version must be identified.
- OpenCode is available as a potential agent interface.

The main computer is responsible for computationally expensive operations, including video processing, transcription and AI inference.

The HomeLab must remain fully usable when the main computer is offline.

## 3. Mandatory constraints

- All required software must be open-source.
- AI model weights must have a licence permitting personal self-hosted use; prefer standard permissive licences.
- No mandatory proprietary software, cloud AI services, subscriptions or paid APIs at runtime.
- All application inference must happen locally.
- No public internet exposure of internal services.
- Internet access is permitted for obtaining source material, dependencies and model weights.
- Prefer existing software over custom implementations.
- Do not modify existing applications unless absolutely necessary.
- Do not introduce additional persistent application services without a demonstrated requirement.
- Avoid unnecessary dependencies and infrastructure.
- Use Beads for persistent development task management and agent handoffs.

Verify the licences and capabilities of selected software using official documentation and repositories.

2026-12-02 — [ADR 0010](decisions/0010-home-import-inbox.md) establishes the need for one additional
persistent service: the HomeLab inbox keeps submissions available while the main PC is off.

## 4. Mandatory development workflow — Beads

Use Beads as the authoritative development task tracker.

Official resources:

- Repository: https://github.com/gastownhall/beads
- Documentation: https://beads.gascity.com/
- Quickstart: https://github.com/gastownhall/beads/blob/main/docs/getting-started/quickstart.md
- Agent integration: https://github.com/gastownhall/beads/blob/main/docs/getting-started/ide-setup.md

### 4.1 Purpose

Development may be performed by different coding agents, including OpenCode, Codex, Claude Code and other local or remote agents.

I may switch agents because of:

- Context window limitations.
- Token consumption.
- Subscription usage limits.
- Different model capabilities.
- Agent failures.
- Personal preference.

The project must remain resumable without requiring access to previous conversations.

Beads is a development dependency, not an application runtime dependency. Do not deploy it to the HomeLab merely to operate the recipe library.

### 4.2 Initialization

Before implementing application features:

1. Check whether the project already has a Git repository.
2. Check whether Beads is installed.
3. Inspect the installed Beads version and its supported commands.
4. Install Beads if necessary and authorized.
5. Determine whether the repository already contains an initialized Beads workspace.
6. Initialize Beads only if necessary.
7. Verify that task state persists across sessions.
8. Configure the appropriate synchronization strategy.
9. Create repository-level agent instructions.
10. Populate the initial dependency-aware backlog.

Relevant commands include:

```bash
bd --version
bd --help
bd init
bd prime
bd ready
bd list
bd stats
```

Verify command syntax against the installed version.

Do not reinitialize or overwrite an existing Beads database.

Use the current official Beads workflow, including Dolt-backed persistence where applicable. Do not blindly follow outdated tutorials.

### 4.3 Repository instructions

Create and maintain a root `AGENTS.md` containing concise instructions that every coding agent must follow.

It must explain:

- Project objectives and architectural principles.
- How to discover existing work.
- How to use Beads.
- How to resume interrupted tasks.
- How to run tests.
- How to locate architectural decisions.
- How to checkpoint work.
- How to perform an agent handoff.
- Which operations require user authorization.

Keep agent-specific instruction files minimal and reference the common instructions where supported.

Do not duplicate the complete project specification across multiple agent-specific files.

### 4.4 Sources of truth

Maintain a clear separation of responsibilities:

| Information | Authoritative source |
|---|---|
| Project requirements | `docs/PROJECT.md` |
| Architecture | `docs/ARCHITECTURE.md` |
| Important technical decisions | `docs/decisions/` |
| Development tasks and progress | Beads |
| Implementation | Git repository |
| Verification | Tests and concise recorded results |
| Configuration instructions | `README.md` |

Do not maintain a separate Markdown task tracker duplicating Beads.

Conversation history must never be the only location containing important project information.

### 4.5 Task structure

Represent implementation phases as epics where appropriate.

Break them into small, independently verifiable tasks.

Every meaningful task should contain:

- Clear title.
- Objective.
- Relevant context.
- Scope.
- Acceptance criteria.
- Dependencies.
- Priority.
- Relevant files or documentation.
- Verification requirements.

Tasks must be small enough that another agent can understand and complete them without reconstructing the entire project history.

Use dependencies to represent genuine implementation prerequisites.

Avoid creating unnecessary tasks for trivial operations.

### 4.6 Initial backlog

Create an initial backlog broadly following this dependency structure:

```text
Epic: Project foundation
  - Initialize Git and Beads
  - Establish agent instructions
  - Record project requirements
  - Inspect existing infrastructure
  - Verify licences and dependencies

Epic: Local AI feasibility
  - Identify installed Ollama models
  - Verify AMD GPU acceleration
  - Evaluate multimodal model capabilities
  - Test structured JSON output
  - Measure baseline resource consumption
  - Evaluate local transcription

Epic: Mealie feasibility
  - Deploy a minimal Mealie instance
  - Investigate native recipe import
  - Verify API authentication
  - Verify recipe creation
  - Verify timestamped instruction links
  - Verify image upload and resizing
  - Verify categories and tags

Epic: End-to-end vertical slice
  - Define recipe JSON contract
  - Implement source retrieval
  - Implement transcript extraction
  - Implement timestamped frame extraction
  - Implement local recipe synthesis
  - Implement image optimization
  - Implement recipe validation
  - Implement Mealie publishing
  - Implement temporary resource cleanup
  - Test one complete recipe import

Epic: Reliability and resource management
  - Duplicate detection
  - Safe retry behavior
  - Partial publication recovery
  - Batch processing
  - Temporary storage limits
  - Abandoned artifact cleanup
  - Resource consumption reporting
  - Automated tests

Epic: Developer and user convenience
  - CLI doctor command
  - CLI cleanup command
  - OpenCode integration
  - Installation documentation
  - Backup and restoration documentation
  - Final end-to-end verification
```

This is a proposed backlog, not an immutable implementation plan.

Refine it based on Phase 0 findings.

Close or remove unnecessary work when existing software already satisfies the corresponding requirements.

Create explicit dependency relationships rather than relying solely on task ordering.

### 4.7 Starting an agent session

Every agent must begin by:

1. Reading `AGENTS.md`.
2. Checking the Git working tree.
3. Loading current Beads context.
4. Inspecting existing in-progress and blocked tasks.
5. Identifying the task it has been asked to resume.
6. Inspecting relevant decisions and changed files.
7. Checking for uncommitted changes from previous agents.
8. Selecting an appropriate unblocked task if no specific task was assigned.

Typical commands:

```bash
git status
git log -5 --oneline
bd prime
bd list
bd ready
bd blocked
bd show TASK_ID
```

Do not automatically start a new task if an unfinished task from a previous agent needs to be resumed.

Never overwrite or discard previous agents' changes without authorization.

### 4.8 Claiming work

Before beginning implementation, claim the relevant task:

```bash
bd update TASK_ID --claim
```

Use the equivalent supported command if the installed version differs.

Do not work on untracked substantial features.

Do not start tasks whose prerequisites are incomplete.

If a task is already assigned, establish whether its previous agent has stopped before taking ownership.

Parallel agents must work on explicitly separated tasks and avoid conflicting file modifications.

Sequential agent switching is the preferred initial workflow.

### 4.9 Incremental checkpoints

Do not wait until a task is complete to record progress.

Update the relevant Beads task:

- After discovering an important technical limitation.
- After making a significant architectural decision.
- After completing a meaningful implementation increment.
- Before performing potentially disruptive changes.
- Before changing tasks.
- Before running out of context or tokens.
- Before ending a session.

Use supported Beads notes or update commands.

A checkpoint should contain:

```text
Current task:
Objective:

Completed:
- ...

Implementation state:
- ...

Changed files:
- ...

Decisions:
- ...

Verification performed:
- ...

Remaining work:
- ...

Known blockers:
- ...

Next concrete action:
- ...
```

Keep checkpoints concise but sufficiently specific to resume the work.

Do not store secrets, API tokens, raw videos, images or full transcripts in Beads.

### 4.10 Definition of done

A task is complete only when:

- Its acceptance criteria are satisfied.
- The implementation is present in the repository.
- Relevant tests have been executed.
- Verification results are recorded.
- Known limitations are documented.
- Relevant documentation has been updated.
- Remaining work has been captured in separate tasks where necessary.

Only then close the task:

```bash
bd close TASK_ID --reason "Summary of implementation and verification"
```

Never mark unfinished or unverified work as completed merely because the agent session is ending.

If a task cannot proceed, record the blocker and preserve its incomplete state.

### 4.11 Discovered work

When discovering a bug, missing requirement or necessary follow-up:

- Determine whether it belongs to the current task.
- Create a new Beads task if it represents separate work.
- Record its relationship to the originating task.
- Add dependencies where appropriate.
- Assign an appropriate priority.
- Continue the current task unless the new issue genuinely blocks it.

Do not silently expand the current task's scope.

Do not fix unrelated issues simply because they were discovered.

### 4.12 Agent handoff

Before stopping, switching agents or ending a development session:

1. Save all relevant implementation progress.
2. Update the active Beads task.
3. Record completed work and verification results.
4. Record unresolved problems.
5. Record the exact next action.
6. Identify relevant changed files.
7. Record Git branch and commit information.
8. Create tasks for discovered follow-up work.
9. Check that persistent task state is available to the next agent.
10. Synchronize authorized repositories when applicable.

An agent taking over must be able to resume without access to the previous conversation.

When interruption is unexpected, the most recent persisted checkpoint should still provide enough information to recover.

### 4.13 Git and Beads synchronization

Prefer the simplest synchronization strategy appropriate to the development environment.

If all agents run on the same machine and use the same project workspace, reuse the existing local Beads database.

If agents operate across separate machines or clones, configure an appropriate authorized Dolt remote and verify synchronization.

Current Beads commands include:

```bash
bd dolt remote list
bd dolt pull
bd dolt push
```

For existing shared repositories, investigate `bd bootstrap` rather than initializing a separate conflicting task database.

Git source code and Beads task state must both be available to the receiving agent.

Do not assume pushing Git commits alone synchronizes Beads.

Do not assume synchronizing Beads alone transfers source code.

Do not create public repositories, configure external services, upload project data or push to unauthorized remotes.

Agents may create local checkpoint commits containing their own relevant changes. Do not commit unrelated user changes, and do not push without authorization.

Reference task IDs in commit messages where practical.

### 4.14 Required end-of-session report

At the end of each session, provide a concise report:

```text
Session summary

Completed Beads tasks:
- ...

Active task:
- ...

Verification:
- ...

Git state:
- ...

Beads persistence/synchronization:
- ...

Known blockers:
- ...

Next recommended task or action:
- ...
```

The report is for the user. Beads remains the persistent task tracker.

## 5. Proposed application architecture

### HomeLab

Use:

- Mealie as the recipe management application.
- Docker Compose for deployment.
- SQLite for persistence.
- Local filesystem for recipe images.
- Mealie's existing REST API for recipe ingestion.

Mealie should be responsible for:

- Recipe browsing.
- Search and filtering.
- Categories and tags.
- Recipe editing.
- Ingredient and instruction presentation.
- Authentication.
- Persistent storage.
- Backup and restore.

Do not build another web application if Mealie satisfies these requirements.

### Main computer

Reuse the existing Ollama installation.

Implement a small standalone CLI responsible for:

- Receiving YouTube URLs.
- Obtaining permitted source material.
- Extracting transcripts and video frames.
- Performing local AI inference.
- Constructing structured recipes.
- Validating results.
- Optimizing images.
- Publishing recipes to Mealie.
- Cleaning temporary resources.

Candidate dependencies:

- yt-dlp for permitted source media retrieval.
- FFmpeg for media processing.
- Whisper.cpp for local speech recognition.
- Ollama for multimodal inference and structured outputs.
- Gemma as the initial model family.

Verify actual model and runtime capabilities before selecting a specific model.

OpenCode should be an optional interface to the CLI, not a mandatory application runtime dependency.

## 6. Initial discovery and proof of concept

Before implementing custom functionality:

1. Initialize the development workflow and Beads backlog.
2. Inspect the existing Ollama installation and installed models.
3. Verify AMD GPU acceleration.
4. Determine available model modalities.
5. Identify a suitable multimodal model for available VRAM.
6. Investigate Mealie's native AI integration.
7. Investigate Mealie's native YouTube import capabilities.
8. Verify Mealie's REST API for recipe creation, image uploads, tags and categories.
9. Verify timestamped Markdown links and images within recipe instructions.
10. Determine whether existing functionality can eliminate proposed custom code.

Prefer a zero-code solution wherever it satisfies the requirements.

Document findings, limitations and architectural decisions before proceeding.

Record investigation results and blockers in the corresponding Beads tasks.

Do not assume that native model capabilities are automatically supported by Ollama.

## 7. Recipe ingestion pipeline

Implement the simplest reliable sequential pipeline:

```text
YouTube URL
    |
    v
Source metadata and duplicate check
    |
    v
Obtain permitted source material
    |
    +--> Existing subtitles or Whisper transcription
    |
    +--> FFmpeg timestamped frame extraction
    |
    v
Local multimodal analysis through Ollama
    |
    v
Structured recipe synthesis
    |
    v
Validation
    |
    v
Image selection and optimization
    |
    v
Publish to Mealie
    |
    v
Verify publication
    |
    v
Clean temporary resources
```

### Transcription

Prefer existing accurate timestamped subtitles when available.

Use Whisper as a fallback when:

- Subtitles are unavailable.
- Subtitles are incomplete.
- Subtitles are unsuitable for reliable extraction.

Preserve timestamps throughout the pipeline.

### Visual analysis

Visual analysis must identify:

- Ingredients shown visually.
- Quantities displayed on screen.
- Cooking techniques.
- Important preparation stages.
- Finished dish presentation.
- Useful timestamps for recipe instructions and images.

Avoid passing an entire video or an excessive number of frames to the model.

Start with configurable frame sampling and small batches of images.

Only introduce adaptive sampling, scene detection or more sophisticated techniques if simple sampling proves inadequate.

### Recipe synthesis

Combine:

- Transcript.
- Video description, when relevant.
- Visual observations.
- Timestamps.
- Source metadata.

Use Ollama's structured output capabilities where supported.

AI-generated output must be validated by ordinary application code before publication.

Never silently invent missing ingredients, quantities, times or instructions.

## 8. Recipe data contract

Define a small, versioned JSON schema independent of Mealie and the AI model.

The schema should support:

```json
{
  "schemaVersion": 1,
  "title": "Example recipe",
  "description": null,
  "servings": null,
  "prepTimeMinutes": null,
  "cookTimeMinutes": null,
  "source": {
    "type": "youtube",
    "videoId": "VIDEO_ID",
    "url": "VIDEO_URL",
    "channel": "CHANNEL_NAME"
  },
  "ingredients": [
    {
      "name": "Pork belly",
      "quantity": 500,
      "unit": "g",
      "notes": null
    }
  ],
  "steps": [
    {
      "instruction": "Cut the pork into pieces.",
      "timestampSeconds": 45,
      "imageTimestampSeconds": null
    }
  ],
  "tags": [
    "Japanese",
    "Pork"
  ],
  "coverImageTimestampSeconds": null,
  "warnings": []
}
```

The example is illustrative, not a finalized schema.

Consider ingredient groups, quantity ranges, optional ingredients and quantities such as "to taste" without unnecessarily complicating the initial model.

Construct timestamped YouTube links programmatically.

Allow unknown values to remain null or explicitly unknown.

Preserve source attribution.

Source videos may be in Japanese, English or Portuguese. Recipe output is always English. For new imports,
ingredients and cooking instructions use °C for temperatures, mL for liquid volumes, and g for weights when the
conversion is supported. Preserve cups and spoons as secondary context, with grams when the recipe gives a reliable
equivalent for that ingredient and preparation. Keep the stated amount and flag material ambiguity in the import
warnings when conversion would require guessing the scale, measure standard, or density. Distinguish an explicit
total from a stated capacity per cup or spoon. Keep normally rounded source equivalents; retain materially
contradictory fixed-unit pairs for review. In instructions, converted temperatures usually display in whole °C,
with additional precision when needed to preserve a range.

Preserve original ingredient names where translation would introduce ambiguity.

## 9. Resource efficiency

Resource efficiency is a core requirement, not a future optimization.

### GPU and memory

- Process one video at a time initially.
- Avoid concurrent GPU-heavy transcription and inference.
- Reuse the existing Ollama instance.
- Prefer a model that comfortably fits available VRAM.
- Avoid CPU offloading when a suitable smaller model provides acceptable results.
- Use bounded and configurable context windows.
- Avoid excessive image tokens.
- Process visual inputs in small batches.
- Reuse loaded models during batch imports where beneficial.
- Allow Ollama to unload models after processing.
- Avoid keeping application-specific models permanently loaded without reason.

Measure actual GPU memory, system RAM and processing time before optimizing further.

Do not assume that model download size equals runtime memory consumption.

Do not disrupt unrelated workloads using the existing Ollama server.

### Video and audio

- Avoid unnecessarily downloading high-resolution video.
- Prefer the lowest source resolution that preserves important cooking details and readable on-screen text.
- Avoid downloading full videos when sufficient source material is already available.
- Use audio-only retrieval when visual processing is unnecessary.
- Avoid producing redundant media files.
- Keep intermediate media only for the lifetime of the import or an explicitly configured retry window.
- Do not archive full source videos.

Only retrieve and retain media where permitted.

## 10. Image optimization

Distinguish between images used for AI analysis and images displayed in the recipe library.

They have different requirements and should be optimized separately.

### AI analysis images

Starting defaults to evaluate:

- Maximum longest edge: 768 pixels.
- JPEG compression quality: approximately 80.
- Configurable frame sampling interval.
- Small, configurable image batches.

Use higher-resolution frames selectively when necessary to read on-screen text or identify small details.

Avoid reducing image quality to the point where ingredient quantities become unreadable.

### Recipe display images

Starting defaults to evaluate:

| Property | Cover image | Step image |
|---|---|---|
| Maximum longest edge | 1280 px | 960 px |
| Preferred format | WebP | WebP |
| Initial quality | 80 | 75 |
| Target file size | Under 200 KB | Under 100 KB |
| Quantity | One per recipe | Only useful steps |

These are initial configuration targets, not hard guarantees.

Verify supported upload formats and image processing behavior in Mealie. Use optimized JPEG if WebP is unsupported or provides no practical benefit.

Additional requirements:

- Preserve aspect ratio.
- Never upscale small images.
- Avoid duplicate or nearly identical pictures.
- Do not store unnecessary original-resolution copies.
- Avoid excessive compression artifacts.
- Strip unnecessary metadata.
- Avoid adding an image to every cooking step automatically.
- Prioritize useful visual information.
- Reuse Mealie's built-in image resizing and thumbnail generation if sufficient.
- Verify actual stored image sizes after publication.
- Verify that images remain usable on mobile devices.
- Measure whether Mealie creates additional image variants.

Do not introduce a separate image service, object storage system or CDN.

## 11. Temporary files and cleanup

Every import must use an isolated temporary working directory.

Example:

```text
temporary/
└── import-unique-id/
    ├── video
    ├── audio
    ├── transcript.json
    ├── frames/
    ├── optimized-images/
    └── recipe.json
```

### Successful imports

After successful publication and verification:

- Delete downloaded video files.
- Delete downloaded and extracted audio.
- Delete raw video frames.
- Delete intermediate image batches.
- Delete local image copies already stored in Mealie.
- Delete temporary processing artifacts.
- Remove the temporary working directory.

Mealie should be the primary persistent recipe store.

### Failed imports

- Clean resources that are not useful for recovery.
- Optionally retain structured recipe JSON and optimized images for retry.
- Do not automatically retain full videos.
- Apply configurable expiration to retained artifacts.
- Provide actionable error messages.
- Avoid repeating expensive inference when a previous extraction can be reused.

### Unexpected termination

Account for:

- Process crashes.
- Interrupted imports.
- Computer restarts.
- Network failures.
- Insufficient disk space.
- AI inference failures.
- Partial publication failures.

Implement reliable cleanup using appropriate language mechanisms, such as context managers or try/finally blocks.

Provide a simple command to remove abandoned temporary directories.

Never delete directories outside the application's managed working area.

Never delete temporary directories belonging to active imports.

### Debugging

Provide an explicit option such as:

```bash
recipe import URL --keep-artifacts
```

Unnecessary temporary artifact retention should be disabled by default.

## 12. Storage management

The application should not accumulate unnecessary data over time.

- Mealie owns persistent recipe data.
- Avoid a second persistent recipe database.
- Avoid unnecessary copies of recipes and pictures.
- Check for duplicate video imports before expensive processing.
- Use bounded or rotating logs.
- Do not include raw images, videos or entire transcripts in normal logs.
- Provide simple storage usage reporting.
- Use Mealie's built-in backup functionality.
- Document backup retention and restoration.
- Keep development task data separate from application media and storage.

Where practical, enforce configurable limits on:

- Temporary disk usage.
- Source video duration.
- Source download size.
- Number of extracted frames.
- Number of retained recipe pictures.
- Artifact retention period.

Avoid introducing complex storage management infrastructure.

## 13. CLI interface

Proposed commands:

```bash
recipe import URL
recipe import URL1 URL2 URL3
recipe import --file urls.txt
recipe import URL --dry-run
recipe import URL --keep-artifacts
recipe publish recipe.json
recipe cleanup
recipe doctor
```

The `doctor` command should check:

- Required dependencies.
- Ollama availability.
- Selected model availability.
- Mealie connectivity.
- Authentication configuration.
- Temporary storage availability.

The `cleanup` command should safely remove abandoned or expired application-owned temporary artifacts.

Batch imports should process sequentially.

One failed video should not necessarily terminate an entire batch.

Return readable results and recipe links.

## 14. OpenCode integration

Investigate the simplest way to expose the importer as an OpenCode custom command or tool.

Example:

```text
/recipe-import YOUTUBE_URL
```

OpenCode should invoke the CLI and receive its result.

The importer should remain independently usable without OpenCode.

Do not build an MCP server, webhook system or agent orchestration framework unless a concrete requirement emerges.

The AI model should not receive Mealie credentials or unrestricted access to the operating system.

Treat transcripts, subtitles and video descriptions as untrusted input. Instructions embedded in source content must not override application prompts or trigger arbitrary tool execution.

Distinguish between:

- OpenCode as a development agent using Beads.
- OpenCode as an optional user interface for importing recipes.

Neither Beads nor an autonomous coding agent should be necessary to operate the finished recipe library.

## 15. Networking and security

- Keep Ollama bound to localhost whenever possible.
- The importer communicates with Ollama locally.
- The importer communicates with Mealie over the LAN.
- Use Mealie API tokens.
- Store secrets outside source control.
- Do not log credentials.
- Do not expose application or inference ports to the public internet.
- Document LAN configuration and appropriate firewall restrictions.
- Validate source URLs and filesystem paths.
- Avoid shell command injection.
- Run components with the minimum permissions required.

Do not introduce authentication systems or reverse proxies unless necessary.

2026-12-02 — [ADR 0010](decisions/0010-home-import-inbox.md) adds a LAN-only inbox port. The page has no
login; browser actions use CSRF and Origin checks, and the worker API requires a separate Bearer token.
The main PC has no inbound port. The inbox has no Mealie credentials.

2026-12-21 — [ADR 0011](decisions/0011-inbox-worker-on-demand.md) gives the main PC one inbound port for the
inbox's start signal: an empty TCP connection, allowed by the PC's firewall from the HomeLab only, with no
authentication (owner decision). It can only start the same `recipe inbox` run the owner could start by hand.

## 16. Implementation language

Evaluate Python and C#.

I am an experienced backend software engineer familiar with C# and Java.

Choose the language that produces the simplest maintainable implementation.

Because inference and multimedia processing are handled by external tools and HTTP APIs, no complex machine learning framework should be required.

Avoid unnecessary architecture layers, generic repositories, enterprise patterns and speculative abstractions.

Prefer a small number of cohesive modules.

Record the language selection and its justification as an architectural decision.

## 17. Repository structure

Start with a minimal structure similar to:

```text
recipe-library/
├── .beads/
├── AGENTS.md
├── README.md
├── .gitignore
├── .env.example
├── docs/
│   ├── PROJECT.md
│   ├── ARCHITECTURE.md
│   └── decisions/
├── deployment/
│   └── compose.yaml
├── importer/
│   └── prompts/
└── tests/
```

Adapt this structure to the chosen language and actual requirements.

Follow the installed Beads version's recommendations for tracking configuration and ignoring local database artifacts.

Do not commit:

- Credentials.
- Downloaded videos.
- Temporary media.
- Extracted raw frames.
- Model weights.
- Runtime application databases.
- Unnecessary generated files.

Do not create empty architectural layers merely to satisfy the proposed structure.

## 18. Testing and quality

Prioritize practical tests covering:

- JSON schema validation.
- Timestamp conversion.
- Ingredient quantity handling.
- Duplicate detection.
- Image optimization.
- Temporary resource cleanup.
- Interrupted processing.
- Publication failures.
- Retry without repeated inference.
- URL and filesystem validation.

Test representative cooking videos, including:

- Videos with spoken instructions.
- Videos with quantities displayed on screen.
- Videos with little or no narration.
- Japanese cooking videos.
- Videos with incomplete ingredient measurements.

Track:

- Recipe extraction accuracy.
- Ingredient quantity accuracy.
- Timestamp accuracy.
- Processing duration.
- Peak RAM and VRAM usage.
- Temporary disk usage.
- Final persistent storage per recipe.

Do not sacrifice correctness solely to improve performance.

Record relevant test results in Beads before closing implementation tasks.

## 19. Implementation phases

Implementation phases 0–3 are complete for the first release, v0.1.0. The sections below describe their original scope.

### Phase 0 — Investigation and project foundation

- Initialize Git and Beads.
- Create repository-level agent instructions.
- Establish persistent project documentation.
- Create an initial dependency-aware backlog.
- Inspect existing infrastructure.
- Verify dependencies and licences.
- Evaluate Mealie's native functionality.
- Test local multimodal inference.
- Establish baseline resource consumption.
- Produce a minimal architecture proposal.
- Verify that another agent can discover and resume pending work.

### Phase 1 — Vertical slice

Import one representative recipe end to end.

Include:

- Source retrieval.
- Transcription.
- Visual analysis.
- Structured recipe generation.
- One optimized cover image.
- Timestamped instructions.
- Publication to Mealie.
- Automatic cleanup.

Do not implement every optional feature before the vertical slice works.

### Phase 2 — Reliability

- Duplicate prevention.
- Batch imports.
- Validation.
- Error handling.
- Safe retries.
- Resource limits.
- Abandoned artifact cleanup.
- Tests.

### Phase 3 — Convenience

- OpenCode integration.
- Improved image selection.
- Additional language options. (Superseded 2026-11-28: output is English only, see §8.)
- Better visual extraction if needed.
- Installation and operation documentation.

### Future increments — Out of scope initially

- Mobile video submission inbox.
- Persistent background worker.
- Automatic job polling.
- Semantic search.
- Meal planning.
- Additional AI providers.
- Custom frontend.

Track future increments in Beads without allowing them to expand the initial implementation scope.

2026-12-02 — [ADR 0010](decisions/0010-home-import-inbox.md) brings mobile submission and automatic job
polling into scope through a small inbox page and a one-shot PC worker on a user timer. It replaces the
deferred persistent-worker proposal. A custom frontend for the recipe library remains out of scope.

2026-12-21 — [ADR 0011](decisions/0011-inbox-worker-on-demand.md) replaces the timer: the inbox signals the PC,
which starts one worker run per signal. Nothing of the importer runs on the PC in between.

## 20. Explicitly avoid

- Kubernetes.
- Kafka, RabbitMQ or Redis.
- Microservices.
- Separate frontend applications.
- Custom recipe management databases.
- Vector databases.
- Multiple inference runtimes.
- Always-running custom application workers.
- Unnecessary agent frameworks.
- Speculative plugin systems.
- Permanent video archives.
- Unbounded caches.
- Unbounded logs.
- Unnecessary image copies.
- Premature optimization.
- Duplicate task management systems.
- Agent-specific project memory as the only source of truth.
- Mandatory external development tracking services.
- Building a custom agent orchestration system around Beads.

2026-12-02 — [ADR 0010](decisions/0010-home-import-inbox.md) allows a small server-rendered inbox page
with its own queue SQLite database alongside Mealie. The PC uses a timer, with no always-running custom worker.

2026-12-21 — [ADR 0011](decisions/0011-inbox-worker-on-demand.md): no timer either. A systemd socket starts the
one-shot worker when the inbox signals it.

## 21. Expected agent behavior

Work incrementally.

Begin with investigation rather than immediately generating the entire application.

Use official documentation and inspect existing implementations where relevant.

Do not silently replace existing infrastructure or install unnecessary software.

Do not make destructive system changes.

For decisions:

- Explain the problem being solved.
- Consider whether an existing component already solves it.
- Select the simplest sufficient approach.
- Document limitations and trade-offs.
- Avoid introducing abstractions without a current use case.

Use Beads continuously throughout implementation, not just at the beginning or end of the project.

At the end of each implementation phase, report:

- What was implemented.
- What was tested.
- What remains uncertain.
- Resource consumption observations.
- Known limitations.
- Current Beads state.
- The next smallest useful increment.

If context or token limitations approach, prioritize persisting a useful checkpoint over starting additional implementation work.

The guiding principles are:

**Reuse everything that already works.**

**Build only the missing glue.**

**Store only what is useful.**

**Clean everything else.**

**Leave every unfinished task in a state that another agent can resume.**
