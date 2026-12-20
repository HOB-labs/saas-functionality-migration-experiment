#!/usr/bin/env bash
# Clone exact study pins. Existing directories are never overwritten.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
clone_pin() { local repo="$1" rev="$2" destination="$3"; test ! -e "$destination" || { printf 'Refusing to overwrite %s\n' "$destination" >&2; return 1; }; git clone "$repo" "$destination"; git -C "$destination" checkout --detach "$rev"; test "$(git -C "$destination" rev-parse HEAD)" = "$rev"; }
mkdir -p "$ROOT/workspaces" "$HOME/fmexp-benchmarks"
clone_pin https://github.com/spring-projects/spring-petclinic.git 818c4136ea971c21674525f9053de0d9c7ad8cfe "$ROOT/workspaces/spring-petclinic"
clone_pin https://github.com/mybatis/jpetstore-6.git 8ca39c33ed99af075d5260e366f596da131440bc "$ROOT/workspaces/jpetstore-6"
clone_pin https://github.com/shopizer-ecommerce/shopizer.git 052d2ed3c026525329405cef433c0aca7dd2cee3 "$ROOT/workspaces/shopizer"
clone_pin https://github.com/apache/ofbiz-framework.git 42819e5ae1d5339d3a204ac06b43e69d46a9c0ae "$HOME/fmexp-benchmarks/ofbiz-framework"
printf '%s\n' 'All benchmark pins were cloned successfully.'
