#!/usr/bin/env bash
# Déplace une issue sur le kanban (GitHub Project) et, avec --assign, l'attribue au compte gh
# courant. Sans statut : affiche le statut et les personnes attribuées.
#   kanban.sh <n° issue> [a-faire|en-cours|en-revue|termine] [--assign] [--force]
# Codes de sortie : 2 usage, 3 issue attribuée à quelqu'un d'autre (relancer avec --force).
set -Eeuo pipefail

OWNER=PatLeGrand
NAME=weather-source-benchmark
PROJECT=1

usage() {
  echo "usage: kanban.sh <n° issue> [a-faire|en-cours|en-revue|termine] [--assign] [--force]" >&2
  exit 2
}

[ $# -ge 1 ] || usage
issue=$1; shift
[[ $issue =~ ^[0-9]+$ ]] || usage
key=""
if [ $# -gt 0 ] && [[ $1 != --* ]]; then key=$1; shift; fi
assign=0; force=0
for a in "$@"; do
  case $a in --assign) assign=1 ;; --force) force=1 ;; *) usage ;; esac
done
[ -n "$key" ] || [ "$assign$force" = 00 ] || usage

# Noms des colonnes en échappements jq : les arguments non ASCII passent mal sous Windows.
A_FAIRE='\u00c0 faire'
TERMINE='Termin\u00e9'
case $key in
  "") status="" ;;
  a-faire) status=$A_FAIRE ;;
  en-cours) status='En cours' ;;
  en-revue) status='En revue' ;;
  termine) status=$TERMINE ;;
  *) usage ;;
esac

project_id=$(gh project view "$PROJECT" --owner "$OWNER" --format json --jq .id)

# Une ligne TSV par issue (la nôtre puis son épic parent) :
# numéro, url, item, nom du statut, id du statut, attribués.
read -r -d '' query <<'GQL' || true
query($owner: String!, $name: String!, $n: Int!) {
  repository(owner: $owner, name: $name) {
    issue(number: $n) {
      ...f
      parent { ...f }
    }
  }
}
fragment f on Issue {
  number url
  assignees(first: 10) { nodes { login } }
  projectItems(first: 20) {
    nodes {
      id project { id }
      fieldValueByName(name: "Status") {
        ... on ProjectV2ItemFieldSingleSelectValue { name optionId }
      }
    }
  }
}
GQL
row='[.number, .url,
      ([.projectItems.nodes[] | select(.project.id == "'"$project_id"'")][0] // {}) as $it
      | ($it.id // "-"), ($it.fieldValueByName.name // "-"), ($it.fieldValueByName.optionId // "-"),
      ([.assignees.nodes[].login] | join(",") | if . == "" then "-" else . end)] | @tsv'
rows=$(gh api graphql -f query="$query" -f owner="$OWNER" -f name="$NAME" -F n="$issue" \
  --jq ".data.repository.issue | ($row), (.parent // empty | $row)")

IFS=$'\t' read -r _ url item current _ assignees <<<"$(sed -n 1p <<<"$rows")"
IFS=$'\t' read -r parent_n parent_url parent_item parent_status parent_opt _ <<<"$(sed -n 2p <<<"$rows")"

if [ -z "$key" ]; then
  echo "#$issue : $current — attribuée à : $assignees"
  [ -z "$parent_n" ] || echo "épic parent #$parent_n : $parent_status"
  exit 0
fi

if [ "$assign" = 1 ]; then
  me=$(gh api user --jq .login)
  if [[ ",$assignees," != *",$me,"* ]] && [ "$assignees" != "-" ] && [ "$force" = 0 ]; then
    echo "#$issue est déjà attribuée à $assignees : demander avant de la prendre (--force)." >&2
    exit 3
  fi
fi

# Champ Status : "<id du champ> <option À faire> <option Terminé> <option visée>".
read -r field_id opt_a_faire opt_termine option_id <<<"$(gh project field-list "$PROJECT" \
  --owner "$OWNER" --format json --jq '.fields[] | select(.name == "Status")
    | [.id] + ([("'"$A_FAIRE"'"), ("'"$TERMINE"'"), ("'"$status"'")] as $want
      | [$want[] as $w | (.options[] | select(.name == $w) | .id) // "-"]) | join(" ")')"
[ "${option_id:--}" != "-" ] || { echo "Colonne introuvable sur le kanban : $key" >&2; exit 1; }

done_steps=""
trap '[ -z "$done_steps" ] || echo "Interrompu après :$done_steps" >&2' ERR

# Attribuer avant de déplacer : un échec laisse la carte où elle était.
if [ "$assign" = 1 ] && [[ ",$assignees," != *",$me,"* ]]; then
  gh issue edit "$issue" --repo "$OWNER/$NAME" --add-assignee "$me" >/dev/null
  done_steps="$done_steps attribuée à $me"
fi

move() { # <item> <url> : ajoute l'issue au Project si besoin, puis règle son statut
  local it=$1
  [ "$it" != "-" ] || it=$(gh project item-add "$PROJECT" --owner "$OWNER" --url "$2" --format json --jq .id)
  gh project item-edit --id "$it" --project-id "$project_id" \
    --field-id "$field_id" --single-select-option-id "$option_id" >/dev/null
}

move "$item" "$url"
done_steps="$done_steps #$issue → $key"
msg="#$issue : $current → $key"
[[ $done_steps != *"attribuée"* ]] || msg="$msg, attribuée à $me"

if [ -n "$parent_n" ]; then
  # Un épic encore à faire passe en cours avec sa première story.
  if [ "$key" = en-cours ] && { [ "$parent_opt" = "-" ] || [ "$parent_opt" = "$opt_a_faire" ]; }; then
    move "$parent_item" "$parent_url"
    msg="$msg ; épic #$parent_n → en-cours"
  fi
  # Dernière story terminée : on prévient, l'épic se déplace à la main.
  if [ "$key" = termine ]; then
    left=$(gh api graphql -F n="$parent_n" -f owner="$OWNER" -f name="$NAME" -f query='
      query($owner: String!, $name: String!, $n: Int!) {
        repository(owner: $owner, name: $name) { issue(number: $n) { subIssues(first: 100) { nodes {
          number projectItems(first: 20) { nodes { project { id }
            fieldValueByName(name: "Status") { ... on ProjectV2ItemFieldSingleSelectValue { optionId } } } }
        } } } }
      }' --jq '[.data.repository.issue.subIssues.nodes[] | select(.number != '"$issue"')
        | select(([.projectItems.nodes[] | select(.project.id == "'"$project_id"'")
          | .fieldValueByName.optionId][0] // "-") != "'"$opt_termine"'")] | length')
    [ "$left" != 0 ] || msg="$msg ; toutes les stories de l'épic #$parent_n sont terminées"
  fi
fi

echo "$msg"
