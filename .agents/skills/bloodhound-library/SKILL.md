---
name: bloodhound-library
description: Integrate Bloodhound for CS2 into a Blood app, update a GitHub dependency pin, or verify the boundary between the CLI and the external library. Use for packaging and consumer work, not routine demo analysis.
---

# Bloodhound for CS2 library integration

Start with `examples/github/` for a standalone consumer. The repository workspace has two members. The CLI imports the local library by path. Independent applications fetch the `lib` subdirectory from GitHub. Keep their package and lockfile in their own repository.

## Add the dependency

In a consumer package outside this workspace, use the tested full commit from `examples/github/package.blood` or a reviewed, published revision containing `lib/package.blood`.

```sh
blood pkg add "github:wcygan/bloodhound@${REV}" --path=lib --name=bloodhound --caps=Fs --caps=Scheduler
blood check
```

Set `REV` to the full commit first. Blood otherwise infers the name `lib` from the path. Inspect `package.lock` for the URL, commit, subdirectory, content hash and transitive `snappy` pin. For an existing dependency, change the manifest's `rev`, run `blood pkg lock`, and review the lockfile diff.

## Call the parser

Install `std.tasks.PoolTasks` in the application. Keep the mapped bytes alive through `prepare_demo_par` and `parse_match`. Pass an explicit dataset mask and snapshot interval. Close the mapping on success and failure. The example uses four ticks per sample and reports player rows, not frame count.

Keep host wiring and argument handling in `cli/` or the consuming executable. If a fetched package requests broad host permissions or fails on `provide`, check the source path and package boundary before changing capabilities.

## Verify a revision

Run the repository gates in `AGENTS.md` and `./examples/test-github.sh` with an optional local demo. The latter tests the published pin, so local library edits alone cannot change its result. For a new pin, use a reachable GitHub commit, regenerate the example lockfile outside the workspace and rerun the script. Preserve the pinned commit in repository history. Publishing or merging requires user authorization.
