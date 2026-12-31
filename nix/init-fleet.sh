show_fleet_usage() {
  cat <<'HELP'
Create a new local Git checkout for a private NixOS fleet.

  t3os-init-fleet NEW_DIRECTORY FLEET_REPO [T3OS_INPUT]

  NEW_DIRECTORY  New local folder to create. Its parent must exist.
                 ../my-fleet creates a sibling of your current directory.

  FLEET_REPO     Your private GitHub repository URL or OWNER/REPO.
                 This becomes the Git origin and the destination for fleet PRs.

  T3OS_INPUT     Optional OS source in the form github:OWNER/REPO[/REF].
                 Use github:mavericm1/t3os-nixed to pin the public OS in
                 flake.lock. Omit this argument to copy the source locally.

From the T3OS Nixed checkout, replace the example GitHub URL with yours.
The -- separates the Nix command from the initializer arguments.

  nix run .#init-fleet -- ../my-fleet \
    https://github.com/example-org/my-fleet github:mavericm1/t3os-nixed

The initializer stages and checks the files locally. Create the private
GitHub repository separately, then review, commit and push when ready.
HELP
}

if (( $# == 1 )) && [[ $1 == --help || $1 == -h ]]; then
  show_fleet_usage
  exit 0
fi

if (( $# < 2 || $# > 3 )) ||
   { (( $# == 3 )) && ! [[ $3 =~ ^github:[A-Za-z0-9-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*(/[A-Za-z0-9_./-]+)?$ ]]; }; then
  show_fleet_usage >&2
  exit 2
fi
repository=$(python3 -I "$source/nix/operator/github_repo.py" "$2")

# A new, independent repository. No remote writes or credentials are needed.
umask 077
mkdir -- "$1"
cd -- "$1"
cp -R "$source/templates/fleet/." .
chmod -R u+w .
if (( $# == 3 )); then
  sed -i "s|path:./t3os-nixed|$3|" flake.nix
else
  cp -R "$source" t3os-nixed
  chmod -R u+w t3os-nixed
fi
sed -i "s|# t3os.fleet.repository = .*|t3os.fleet.repository = \"$repository\";|" common.nix
git init -q -b main
git remote add origin "https://github.com/$repository.git"
git add -- .
nix flake lock
git add -- flake.lock
nix flake check --no-build --no-update-lock-file
echo "Fleet prepared at $PWD for $repository. Review the staged files, then commit and push to your private repository."
