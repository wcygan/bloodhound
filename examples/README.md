# Bloodhound for CS2 as a GitHub dependency

Run from the repository root with Blood 0.0.25 and GitHub access.

```sh
./examples/test-github.sh
./examples/test-github.sh /path/to/match.dem
```

The script copies the [consumer](github/main.blood) and [manifest](github/package.blood) into a temporary directory outside the workspace. Blood resolves the Git dependency and its transitive dependency. The script compares the regenerated lockfile with the [checked-in lock](github/package.lock), fetches packages, tests the public parser on a truncated header, and builds the executable. With a demo it also prints round, kill and player snapshot counts at a four-tick sampling interval.

To update the pin, copy the consumer and manifest to a fresh directory outside the repository, change `rev` to the full GitHub commit, and run `blood pkg lock` there. Copy both package files back here and rerun the script. Review any changes to the dependency hashes or capabilities. Local engine edits do not affect this example until the pin changes.
