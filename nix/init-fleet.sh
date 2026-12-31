if (( $# < 2 || $# > 3 )) ||
   { (( $# == 3 )) && ! [[ $3 =~ ^github:[A-Za-z0-9-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*(/[A-Za-z0-9_./-]+)?$ ]]; }; then
  echo "Usage: t3os-init-fleet NEW_DIRECTORY GITHUB_REPO_URL [github:OWNER/T3OS-NIXED[/REF]]" >&2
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
