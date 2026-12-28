#!/usr/bin/env bash
# Checks that the comparisons with Python notice mistakes. Each case plants one in a copy of the
# Rust scanners and runs compare-projects.sh, then compare-scanners.py. One of them has to fail.
# Give words to run only the cases whose name has one of them.
set -uo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
python=$here/../.venv/bin/python
code=$(cd "$here/../../venation/.tools/projects/code" && pwd)
place=$(mktemp -d)
trap 'rm -rf "$place"' EXIT
export PATH=${CARGO_HOME:-$HOME/.cargo}/bin:$PATH

# name | file | the code | what it becomes
cases=(
  "nothing changed|syntax.rs||"
  "the last line is left out|syntax.rs|u64::from(end.column > 0)|0"
  "comments count as code|syntax.rs|c.at.is_named() \&\& !c.at.is_extra()).collect()|c.at.is_named()).collect()"
  "one character more|syntax.rs|const LONGEST: usize = 160|const LONGEST: usize = 161"
  "length in bytes|syntax.rs|value.chars().count() <= LONGEST|value.len() <= LONGEST"
  "white space as in Rust|syntax.rs| \|\| ('\\\\x1c'..='\\\\x1f').contains(\&c)|"
  "missing code isn't counted|syntax.rs| \|\| node.at.is_missing()|"
  "a repeated name moves|syntax.rs|Some(at) => self.entries\[\*at\].1 = value|Some(at) => { let at = *at; self.entries.remove(at); self.entries.push((name.clone(), value)); self.position = self.entries.iter().enumerate().map(\|(i, (n, _))\| (n.clone(), i)).collect(); }"
  "no reopened namespaces|languages/cpp.rs|(0..=self.names.len()).rev()|(1..=self.names.len()).rev()"
  "maps hold their keys|languages/cpp.rs|{ last } else { first }|{ first } else { first }"
  "public by default|languages/cpp.rs|{ \"private\" } else { \"public\" }|{ \"public\" } else { \"public\" }"
  "const is left out|languages/cpp.rs|{ \" const\" }|{ \"\" }"
  "Foo a(b) is a function|languages/cpp.rs|return !params.is_empty() \&\& params.iter().all(is_value)|return false"
  "auto has a type|languages/cpp.rs|\&\[\"placeholder_type_specifier\", \"auto\", \"decltype\"\]|\&[\"auto\"]"
  "falls through twice|languages/cpp.rs|            waiting.clear();|"
  "initializers aren't read|languages/cpp.rs|c.kind() == \"field_initializer_list\"|c.kind() == \"none\""
  "= default is a declaration|languages/cpp.rs|body.is_some() \|\| default|body.is_some()"
  "make_shared makes nothing|languages/cpp.rs|\[\"make_unique\", \"make_shared\"\]|[\"make_unique\"]"
  "crate is a module|languages/rust.rs|if first == \"crate\"|if first == \"\""
  "super goes nowhere|languages/rust.rs|module = split_last(module).0;|"
  "Cow holds its first|languages/rust.rs|\[\"HashMap\", \"BTreeMap\", \"Cow\"\]|[\"HashMap\", \"BTreeMap\"]"
  "where clauses aren't read|languages/rust.rs|node.child(\&\[\"where_clause\"\])|node.child(\&[\"none\"])"
  "an import can be itself|languages/rust.rs|            target.candidates.retain(.candidate. \*candidate != full);|"
  "tools share a crate|languages/rust.rs|.filter(._. rest.split('/').next() != Some(\"bin\"))|"
  "the last root wins|languages/rust.rs| \&\& !self.roots.contains_key(\&place)|"
  "patterns in order|languages/rust.rs|stack.extend(node.named().into_iter()|stack.extend(node.named().into_iter().rev()"
  "Box::new gives a call|languages/rust.rs|== \"Box\" \&\& made|== \"Bax\" \&\& made"
  "a range gives an element|languages/rust.rs|return if is_range { of }|return if false { of }"
  "patterns match from the top|scan.rs|path.split('/').any(|path.split('/').take(1).any("
  "a set can't be inverted|scan.rs|contains(\&char)) != \*except|contains(\&char))"
  "changes aren't seen|scan.rs|{ \"-dirty\" }|{ \"\" }"
  "endings in capitals|scan.rs|.to_string_lossy().to_lowercase()|.to_string_lossy().to_string()"
)

try() {
  local name file from to copy words=("${@:2}")
  IFS='~' read -r name file from to < <(sed 's/\\|/\x01/g; s/|/~/g; s/\x01/|/g' <<<"$1")
  copy=$(mktemp -d "$place/XXXX")
  mkdir -p "$copy/canopy" && cp -r "$here/src" "$here/Cargo.toml" "$here/Cargo.lock" "$copy/canopy"
  sed -i "s#\.\./\.\./venation#$(cd "$here/../../venation" && pwd)#" "$copy/canopy/Cargo.toml"
  if [ -n "$from" ]; then
    sed -i "s~$from~$to~" "$copy/canopy/src/$file"
    if cmp -s "$copy/canopy/src/$file" "$here/src/$file"; then echo "BAD   $name: nothing to change"; return 1; fi
  fi
  if ! cargo build -q --release --offline --manifest-path "$copy/canopy/Cargo.toml" >"$copy/log" 2>&1; then
    echo "BAD   $name: it doesn't build"; grep -m3 -A5 '^error' "$copy/log"; return 1
  fi
  export CANOPY_RUST=$copy/canopy/target/release/canopy TMPDIR=$copy
  local by=""
  timeout 300 "$here/tools/compare-projects.sh" >"$copy/log" 2>&1 || by+=" projects"
  timeout 300 "$python" "$here/tools/compare-scanners.py" files 1 1500 "$code"/{firmware-v2,sensor-v2,InfiniTime,ripgrep} \
    >"$copy/log" 2>&1 || by+=" files"
  timeout 300 "$python" "$here/tools/compare-scanners.py" folders 1 300 >"$copy/log" 2>&1 || by+=" folders"
  rm -rf "$copy"
  if [ -n "$from" ]; then
    if [ -n "$by" ]; then echo "ok    $name: noticed by$by"; else echo "BAD   $name: not noticed"; return 1; fi
  elif [ -n "$by" ]; then
    echo "BAD   $name: failed in$by"; return 1
  else
    echo "ok    $name: all the same"
  fi
}

bad=0 count=0
for case in "${cases[@]}"; do
  if [ $# -gt 0 ]; then
    wanted=0
    for word in "$@"; do [[ ${case%%|*} == *"$word"* ]] && wanted=1; done
    [ $wanted -eq 1 ] || continue
  fi
  while [ "$(jobs -rp | wc -l)" -ge 8 ]; do wait -n || bad=$((bad + 1)); done
  try "$case" &
  count=$((count + 1))
done
while [ -n "$(jobs -p)" ]; do wait -n || bad=$((bad + 1)); [ -n "$(jobs -rp)" ] || break; done
echo "$count cases, $bad not as expected"
[ $bad -eq 0 ]
