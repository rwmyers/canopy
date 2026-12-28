#!/usr/bin/env bash
# Checks that the comparisons with Python notice mistakes. Each case plants one in a copy of the
# Rust scanners and runs compare-projects.sh, then compare-scanners.py. One of them has to fail.
# Give words to run only the cases that have one of them, such as a name or python.rs.
set -uo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
python=$here/../.venv/bin/python
code=$(cd "$here/../../venation/.tools/projects/code" && pwd)
place=$(mktemp -d)
trap 'rm -rf "$place"' EXIT
mkdir "$place/target"
export CARGO_TARGET_DIR=$place/target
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
  "overrides aren't found|languages/python.rs|            files\\[file\\].functions\\[function\\].r#virtual = true;|"
  "private methods are overridden|languages/python.rs|let is_private = name.starts_with|let is_private = false \\&\\& name.starts_with"
  "every constructor is overridden|languages/python.rs|(\\*name != \"__init__\" \|\| is_remade)|true"
  "bases in the other order|languages/python.rs|bases\\[entry\\].iter().rev()|bases[entry].iter()"
  "a shared base stays first|languages/python.rs|        found.retain(.known. \\*known != entry);|"
  "imports skip their own root|languages/python.rs|starts.extend(\\[self.root(path), \"\"\\]);|starts.extend([\"\"]);"
  "a project can't import itself|languages/python.rs|self.paths.contains(\"__init__.py\") \\&\\&|false \\&\\&"
  "one dot too many|languages/python.rs|let up = name.len() - rest.len() - 1;|let up = name.len() - rest.len();"
  "packages don't hold their files|languages/python.rs|        for (name, target) in self.language.above(self.path) {|        for (name, target) in self.language.above(\"\") {"
  "nonlocal isn't seen|languages/python.rs|item.kind() == \"nonlocal_statement\"|item.kind() == \"none\""
  "globals stay local|languages/python.rs|        counts.remove(\\&name);|"
  "case gives no names|languages/python.rs|count(\\&mut counts, captured(node), 2)|count(\\&mut counts, Vec::new(), 2)"
  "a dict gives its values|languages/python.rs|let values = Type { element: Some(Box::new(value.clone())), ..Type::default() };|let values = value.clone();"
  "methods see their class's names|languages/python.rs|usize::from(self.owner.is_some())|0"
  "__init__ isn't first|languages/python.rs|        methods.sort_by_key(.(is_other, _, _). \\*is_other);|"
  "fields of two types keep one|languages/python.rs|kinds.all(.kind. kind.is_some_and(.kind. kind.text == first.text)).then_some(first)|Some(first)"
  "cls() makes nothing|languages/python.rs|result = Some(Expr::Typed|let _ = Some(Expr::Typed"
  "with gives the object itself|languages/python.rs|name: \"__enter__\".to_string()|name: \"__exit__\".to_string()"
  "Protocols aren't virtual|languages/python.rs|is_method \\&\\& scope.bases.iter().any(is_protocol)|false"
  "else runs in the loop's place|languages/python.rs|                self.otherwise(node, scope, out);|"
  "None counts as a type|languages/python.rs|    parts.retain(.part. part.text != \"None\");|"
  "a lambda's names are outside|languages/python.rs|\\&scope.local(params.iter().map(bare_name))|\\&scope.local([])"
  "patterns match from the top|scan.rs|path.split('/').any(|path.split('/').take(1).any("
  "a set can't be inverted|scan.rs|contains(\&char)) != \*except|contains(\&char))"
  "changes aren't seen|scan.rs|{ \"-dirty\" }|{ \"\" }"
  "endings in capitals|scan.rs|.to_string_lossy().to_lowercase()|.to_string_lossy().to_string()"
)

try() {
  local name file from to copy words=("${@:2}")
  IFS='~' read -r name file from to < <(sed 's/\\|/\x01/g; s/|/~/g; s/\x01/|/g' <<<"$1")
  copy=$(mktemp -d "$place/XXXX")
  mkdir -p "$copy/rust" && cp -r "$here/src" "$here/Cargo.toml" "$here/Cargo.lock" "$copy/rust"
  ln -s "$here/../canopy" "$copy/canopy" # the web UI and the schemas
  sed -i "s#\.\./\.\./venation#$(cd "$here/../../venation" && pwd)#" "$copy/rust/Cargo.toml"
  if [ -n "$from" ]; then
    sed -i "s~$from~$to~" "$copy/rust/src/$file"
    if cmp -s "$copy/rust/src/$file" "$here/src/$file"; then echo "BAD   $name: nothing to change"; return 1; fi
  fi
  # One at a time, so that the libraries are built only once. Cargo goes by the time a file was changed
  if ! flock "$place/target" sh -c 'find "$1/rust/src" -name "*.rs" -exec touch {} + && cargo build -q --release --offline --manifest-path "$1/rust/Cargo.toml" &&
      cp "$CARGO_TARGET_DIR/release/canopy" "$1/program"' - "$copy" >"$copy/log" 2>&1; then
    echo "BAD   $name: it doesn't build"; grep -m3 -A5 '^error' "$copy/log"; return 1
  fi
  export CANOPY_RUST=$copy/program TMPDIR=$copy
  local by=""
  timeout 300 "$here/tools/compare-projects.sh" >"$copy/log" 2>&1 || by+=" projects"
  timeout 300 "$python" "$here/tools/compare-scanners.py" files 1 1500 "$code"/{firmware-v2,sensor-v2,InfiniTime,ripgrep} \
    >"$copy/log" 2>&1 || by+=" files"
  timeout 300 "$python" "$here/tools/compare-scanners.py" python 1 250 "$code"/{pip,notes-v2} >"$copy/log" 2>&1 || by+=" python"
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
    for word in "$@"; do [[ $case == *"$word"* ]] && wanted=1; done
    [ $wanted -eq 1 ] || continue
  fi
  while [ "$(jobs -rp | wc -l)" -ge 8 ]; do wait -n || bad=$((bad + 1)); done
  try "$case" &
  count=$((count + 1))
done
while [ -n "$(jobs -p)" ]; do wait -n || bad=$((bad + 1)); [ -n "$(jobs -rp)" ] || break; done
echo "$count cases, $bad not as expected"
[ $bad -eq 0 ]
