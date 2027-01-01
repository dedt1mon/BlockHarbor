use super::{Api, Destination, Installed, Kind, Pick, Plan, Result, Version};
use crate::mods::api::{self, Dependency, ModFile, Project};

fn archive<'a>(
    destination: Destination,
    game: &str,
    id: &str,
    v: &'a Version,
) -> Option<&'a ModFile> {
    match destination {
        Destination::Visual(kind) => api::visual::archive(kind, game, id, v),
        Destination::Data => api::datapacks::archive(v, id, game),
    }
}

use std::collections::{BTreeMap, BTreeSet, HashMap, VecDeque};
use std::rc::Rc;

const PROJECTS: usize = 64;
const EDGES: usize = 1024;
const LIMIT: &str = "Слишком много зависимостей. Проверь состав выбранного проекта.";
const BAD: &str = "Modrinth вернул несовместимые сведения о проекте или версии.";
const PIN: &str = "Для одного проекта нужны разные версии.";

pub(super) trait Catalog {
    fn project(&self, id: &str) -> Result<Project>;
    fn version(&self, id: &str) -> Result<Version>;
    fn choose(&self, kind: Kind, game: &str, id: &str, pin: &str) -> Result<Version>;
    fn data(&self, game: &str, id: &str, pin: &str) -> Result<Version>;
    fn identify(&self, hashes: &[String]) -> Result<HashMap<String, Version>>;
}

impl Catalog for Api {
    fn project(&self, id: &str) -> Result<Project> {
        Api::project(self, id)
    }
    fn version(&self, id: &str) -> Result<Version> {
        Api::version(self, id)
    }
    fn choose(&self, kind: Kind, game: &str, id: &str, pin: &str) -> Result<Version> {
        self.visual_file(kind, game, id, pin).map(|(v, _)| v)
    }
    fn data(&self, game: &str, id: &str, pin: &str) -> Result<Version> {
        self.data_file(game, id, pin).map(|(v, _)| v)
    }
    fn identify(&self, hashes: &[String]) -> Result<HashMap<String, Version>> {
        self.hashes(hashes)
    }
}

fn key(id: &str) -> bool {
    !id.is_empty()
        && id.len() <= 96
        && id
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_'))
}

fn clean(text: &str, limit: usize) -> String {
    text.trim()
        .chars()
        .filter(|c| !c.is_control())
        .take(limit)
        .collect()
}

fn label(v: &Version) -> String {
    if v.name.trim().is_empty() {
        v.project_id.clone()
    } else {
        clean(&v.name, 128)
    }
}

fn matches_hash(v: &Version, hash: &str) -> bool {
    key(&v.id)
        && key(&v.project_id)
        && v.files
            .iter()
            .any(|f| f.sha512 == hash && hash.len() == 128)
}

struct Existing<'a> {
    local: &'a Installed,
    origin: Rc<Version>,
}

#[derive(Default)]
struct Need {
    parents: BTreeSet<String>,
    pins: BTreeMap<String, String>,
}

impl Need {
    fn pin(&mut self, version: &str, parent: String) {
        self.pins.entry(version.into()).or_insert(parent);
    }
    fn exact(&self) -> Result<&str> {
        let mut pins = self.pins.iter();
        match (pins.next(), pins.next()) {
            (Some((a, left)), Some((b, right))) => Err(format!(
                "{PIN} Для «{left}» нужна {a}, для «{right}» нужна {b}."
            )),
            (Some((id, _)), _) => Ok(id),
            _ => Ok(""),
        }
    }
    fn reason(&self) -> String {
        if self.parents.is_empty() {
            "Выбранный проект".into()
        } else {
            format!(
                "Требуется для {}",
                self.parents.iter().cloned().collect::<Vec<_>>().join(", ")
            )
        }
    }
}

type Selection = BTreeMap<String, Rc<Version>>;
type Requirements = BTreeMap<String, Need>;

struct Graph<'a> {
    source: &'a dyn Catalog,
    kind: Destination,
    game: &'a str,
    local: &'a [Installed],
    existing: Vec<Existing<'a>>,
    projects: HashMap<String, Rc<Project>>,
    owners: HashMap<String, String>,
    choices: BTreeMap<(String, String), Result<Rc<Version>>>,
}

pub(super) fn solve(
    source: &dyn Catalog,
    kind: impl Into<Destination>,
    game: &str,
    project: &str,
    version: &str,
    installed: &[Installed],
) -> Result<Plan> {
    if !key(project) || (!version.is_empty() && !key(version)) {
        return Err(BAD.into());
    }
    let kind = kind.into();
    let mut g = Graph {
        source,
        kind,
        game,
        local: installed,
        existing: Vec::new(),
        projects: HashMap::new(),
        owners: HashMap::new(),
        choices: BTreeMap::new(),
    };
    let root = g.project(project)?;
    if g.destination(&root)? != Some(kind) {
        return Err(BAD.into());
    }
    let mut plan = Plan {
        description: clean(&root.description, 2048),
        ..Default::default()
    };
    g.identify();
    let mut selected = Selection::new();
    let mut seen = BTreeSet::new();
    // Rebuild requirements from the reachable set each pass. A late pin
    // can replace a parent and invalidate the whole subtree under it.
    for _ in 0..=2 * PROJECTS {
        let needs = g.requirements(&selected, project, version)?;
        let mut next = Selection::new();
        let mut error = None;
        let mut external = BTreeMap::new();
        for (id, need) in &needs {
            match g.choose(id, need, id == project, version) {
                Ok(Some(v)) => {
                    next.insert(id.clone(), v);
                }
                Ok(None) => {
                    let pin = need.exact()?;
                    if !pin.is_empty() && g.owner(pin)? != *id {
                        return Err(BAD.into());
                    }
                    external.insert(id.clone(), pin.to_string());
                }
                Err(e) => {
                    error.get_or_insert_with(|| format!("{} · {e}", need.reason()));
                    if let Some(v) = selected.get(id) {
                        next.insert(id.clone(), v.clone());
                    }
                }
            }
        }
        let signature = |set: &Selection| {
            set.iter()
                .map(|(k, v)| (k.clone(), v.id.clone()))
                .collect::<Vec<_>>()
        };
        let state = signature(&next);
        if state == signature(&selected) {
            if let Some(err) = error {
                return Err(err);
            }
            plan.mods = external;
            g.finish(&mut plan, project, &selected, &needs)?;
            return Ok(plan);
        }
        if !seen.insert(state) {
            break;
        }
        selected = next;
    }
    Err("Конфликт зависимостей. Выбранные версии требуют взаимоисключающих изменений.".into())
}

impl<'a> Graph<'a> {
    fn identify(&mut self) {
        let mut unknown = BTreeSet::new();
        for local in self.local {
            if let Some(v) = local
                .origin
                .as_ref()
                .filter(|v| matches_hash(v, &local.sha512))
            {
                self.existing.push(Existing {
                    local,
                    origin: Rc::new(v.clone()),
                });
            } else if local.dest != Destination::Data
                && local.sha512.len() == 128
                && local.sha512.bytes().all(|b| b.is_ascii_hexdigit())
            {
                unknown.insert(local.sha512.clone());
            }
        }
        if unknown.is_empty() {
            return;
        }
        let hashes = unknown.into_iter().collect::<Vec<_>>();
        let Ok(found) = self.source.identify(&hashes) else {
            // A catalog outage has no bearing on the actual local ZIP.
            return;
        };
        for local in self.local {
            if local.dest == Destination::Data
                || hashes.binary_search(&local.sha512).is_err()
                || local
                    .origin
                    .as_ref()
                    .is_some_and(|v| matches_hash(v, &local.sha512))
            {
                continue;
            }
            if let Some(v) = found
                .get(&local.sha512)
                .filter(|v| matches_hash(v, &local.sha512))
            {
                self.existing.push(Existing {
                    local,
                    origin: Rc::new(v.clone()),
                });
            }
        }
    }

    fn project(&mut self, id: &str) -> Result<Rc<Project>> {
        if let Some(p) = self.projects.get(id) {
            return Ok(p.clone());
        }
        if !key(id) {
            return Err(BAD.into());
        }
        if self.projects.len() >= 2 * PROJECTS {
            return Err(LIMIT.into());
        }
        let p = Rc::new(self.source.project(id)?);
        if p.id != id {
            return Err(BAD.into());
        }
        self.projects.insert(id.into(), p.clone());
        Ok(p)
    }

    fn owner(&mut self, pin: &str) -> Result<String> {
        if !key(pin) {
            return Err(BAD.into());
        }
        if let Some(id) = self.owners.get(pin) {
            return Ok(id.clone());
        }
        if let Some(i) = self.existing.iter().find(|i| i.origin.id == pin) {
            return Ok(i.origin.project_id.clone());
        }
        if self.owners.len() >= 2 * PROJECTS {
            return Err(LIMIT.into());
        }
        let v = self.source.version(pin)?;
        if v.id != pin || !key(&v.project_id) {
            return Err(BAD.into());
        }
        self.owners.insert(pin.into(), v.project_id.clone());
        Ok(v.project_id)
    }

    fn requirements(
        &mut self,
        selected: &Selection,
        root: &str,
        version: &str,
    ) -> Result<Requirements> {
        let mut needs = Requirements::new();
        let first = needs.entry(root.into()).or_default();
        if !version.is_empty() {
            first.pin(version, "Выбранный проект".into());
        }
        let mut queue = VecDeque::from([root.to_owned()]);
        let mut edges = 0;
        while let Some(id) = queue.pop_front() {
            let Some(v) = selected.get(&id) else { continue };
            edges += v.dependencies.len();
            if edges > EDGES {
                return Err(LIMIT.into());
            }
            for d in v
                .dependencies
                .iter()
                .filter(|d| d.dependency_type == "required")
            {
                let child = match (&d.project_id, &d.version_id) {
                    (Some(id), _) if key(id) => id.clone(),
                    (None, Some(pin)) => self.owner(pin)?,
                    _ => {
                        return Err(format!(
                            "У «{}» не указан проект обязательной зависимости.",
                            label(v)
                        ))
                    }
                };
                if !needs.contains_key(&child) {
                    if needs.len() >= PROJECTS {
                        return Err(LIMIT.into());
                    }
                    queue.push_back(child.clone());
                }
                let is_root = child == root;
                let need = needs.entry(child).or_default();
                if let Some(pin) = &d.version_id {
                    if !key(pin) {
                        return Err(BAD.into());
                    }
                    need.pin(pin, label(v));
                }
                if !is_root {
                    need.parents.insert(label(v));
                }
            }
        }
        // Active third parties may require an exact version of a project
        // being replaced. Do not retain constraints from superseded releases.
        for n in 0..self.existing.len() {
            let i = &self.existing[n];
            if !i.local.enabled
                || (i.origin.project_id != root && needs.contains_key(&i.origin.project_id))
            {
                continue;
            }
            let origin = i.origin.clone();
            for d in origin
                .dependencies
                .iter()
                .filter(|d| d.dependency_type == "required")
            {
                let Some(pin) = d.version_id.as_deref() else {
                    continue;
                };
                let id = match &d.project_id {
                    Some(id) => id.clone(),
                    None => self.owner(pin)?,
                };
                // Existing dependents keep using their already satisfied
                // pin. A user-selected root no longer supersedes that ZIP.
                if id == root && self.existing.iter().any(|other| {
                    other.local.enabled && other.origin.project_id == root && other.origin.id == pin
                }) {
                    continue;
                }
                if let Some(need) = needs.get_mut(&id).filter(|_| selected.contains_key(&id)) {
                    if !key(pin) {
                        return Err(BAD.into());
                    }
                    need.pin(pin, label(&origin));
                }
            }
        }
        Ok(needs)
    }

    fn destination(&self, p: &Project) -> Result<Option<Destination>> {
        match p.project_type.as_str() {
            "shader" if p.client_side != "unsupported" => {
                Ok(Some(Destination::Visual(Kind::Shader)))
            }
            "resourcepack" if p.client_side != "unsupported" => {
                Ok(Some(Destination::Visual(Kind::Resource)))
            }
            "datapack" | "mod" if self.kind == Destination::Data => Ok(Some(Destination::Data)),
            "mod" if p.client_side != "unsupported" => Ok(None),
            "datapack" => Err(format!(
                "Для «{}» нужно выбрать мир в разделе «Датапаки».",
                clean(&p.title, 128)
            )),
            _ => Err(format!(
                "Нет совместимой версии обязательного проекта «{}».",
                clean(&p.title, 128)
            )),
        }
    }

    fn choose(
        &mut self,
        id: &str,
        need: &Need,
        root: bool,
        manual: &str,
    ) -> Result<Option<Rc<Version>>> {
        let pin = need.exact()?;
        let project = self.project(id)?;
        let Some(dest) = self.destination(&project)? else {
            return Ok(None);
        };
        let allow_alpha = root && !manual.is_empty();
        let mut current = self
            .existing
            .iter()
            .filter(|i| !root && i.local.enabled && i.origin.project_id == id);
        let active = current.next();
        if let (Some(a), Some(b)) = (active, current.next()) {
            // Reuse identical active dependency copies, but never pick a
            // victim for replacement among distinct user-installed ZIPs.
            let same = |other: &Existing<'_>| {
                other.origin.id == a.origin.id
                    && other.local.sha512 == a.local.sha512
                    && other.local.dest == dest
            };
            if (pin.is_empty() || pin == a.origin.id)
                && same(a) && same(b) && current.all(same)
                && archive(dest, self.game, id, &a.origin)
                    .is_some_and(|f| f.sha512 == a.local.sha512)
            {
                return Ok(Some(a.origin.clone()));
            }
            return Err(format!(
                "Включены две версии одного проекта. Отключи один из файлов «{}» и «{}».",
                a.local.file, b.local.file
            ));
        }
        if !root || !pin.is_empty() {
            let known = self
                .existing
                .iter()
                .filter(|i| {
                    let v = &i.origin;
                    v.project_id == id
                        && (pin.is_empty() || pin == v.id)
                        && (i.local.enabled || v.version_type != "alpha" || allow_alpha)
                        && i.local.dest == dest
                        && archive(dest, self.game, id, v)
                            .is_some_and(|f| f.sha512 == i.local.sha512)
                })
                .max_by_key(|i| {
                    (
                        i.local.enabled,
                        i.origin.version_type == "release",
                        &i.origin.date_published,
                    )
                });
            if let Some(i) = known {
                return Ok(Some(i.origin.clone()));
            }
        }
        let key = (id.to_owned(), pin.to_owned());
        if !self.choices.contains_key(&key) && self.choices.len() >= 2 * PROJECTS {
            return Err(LIMIT.into());
        }
        let v = self
            .choices
            .entry(key)
            .or_insert_with(|| {
                match dest {
                    Destination::Visual(kind) => self.source.choose(kind, self.game, id, pin),
                    Destination::Data => self.source.data(self.game, id, pin),
                }
                .map(Rc::new)
            })
            .clone();
        // Modrinth v2 also labels datapacks as mods. Consider a JAR only
        // after a successful query showing no matching ZIP, never on a timeout.
        if !root
            && project.project_type == "mod"
            && project.client_side != "unsupported"
            && v.as_ref().is_err_and(|e| e == api::datapacks::MISSING)
        {
            return Ok(None);
        }
        let v = v?;
        if (!pin.is_empty() && v.id != pin) || archive(dest, self.game, id, &v).is_none() {
            return Err(BAD.into());
        }
        if v.version_type == "alpha" && !allow_alpha {
            return Err(format!(
                "Для «{}» нужна альфа-версия. Выбери её отдельно в каталоге и подтверди установку.",
                label(&v)
            ));
        }
        if let Some(i) = active {
            if pin.is_empty() && v.date_published < i.origin.date_published {
                return Err(format!("Предложенный выпуск «{}» старше установленного. Для возврата к нему выбери версию вручную.",label(&v)));
            }
        }
        Ok(Some(v))
    }

    fn finish(
        &mut self,
        plan: &mut Plan,
        root: &str,
        selected: &Selection,
        needs: &Requirements,
    ) -> Result<()> {
        // Evaluate negative edges both ways against the final enabled set.
        // Match project only, exact version only, and the pair independently.
        let mut optional = BTreeMap::new();
        {
            let active = self
                .existing
                .iter()
                .filter(|i| {
                    i.local.enabled
                        && (i.origin.project_id == root || !selected.contains_key(&i.origin.project_id))
                })
                .map(|i| i.origin.as_ref())
                .chain(selected.values().map(Rc::as_ref))
                .collect::<Vec<_>>();
            let mut index = BTreeMap::new();
            for &v in &active {
                let p = Some(v.project_id.as_str());
                let id = Some(v.id.as_str());
                index.insert((p, None), v);
                index.insert((None, id), v);
                index.insert((p, id), v);
            }
            let target = |d: &Dependency| {
                index
                    .get(&(d.project_id.as_deref(), d.version_id.as_deref()))
                    .copied()
            };
            for v in active {
                for dep in &v.dependencies {
                    match dep.dependency_type.as_str() {
                        "incompatible" => {
                            if let Some(other) = target(dep) {
                                if selected.contains_key(&v.project_id)
                                    || selected.contains_key(&other.project_id)
                                {
                                    return Err(format!("«{}» и «{}» несовместимы по данным Modrinth. Отключи конфликтующий пакет или выбери другую версию.",label(v),label(other)));
                                }
                            }
                        }
                        "optional"
                            if selected.contains_key(&v.project_id) && target(dep).is_none() =>
                        {
                            let pair = (dep.project_id.clone(), dep.version_id.clone());
                            optional.entry(pair).or_insert_with(|| label(v));
                        }
                        _ => {}
                    }
                }
            }
        }
        let mut hashes = BTreeSet::new();
        for (project, v) in selected {
            let dest = self.destination(&self.projects[project])?.ok_or(BAD)?;
            let file = archive(dest, self.game, project, v).ok_or(BAD)?;
            plan.selected.push(v.as_ref().clone());
            if !hashes.insert(&file.sha512) {
                return Err(
                    "У нескольких проектов одинаковый ZIP. Проверь состав зависимостей.".into(),
                );
            }
            // Only dependencies are reused or updated. A manual root
            // always gets a fresh path, with every prior version retained.
            if project != root && self.local.iter().any(|i| {
                i.dest == dest && i.enabled && i.sha512 == file.sha512
            }) {
                continue;
            }
            let current = self.existing.iter().find(|i| {
                project != root && i.local.enabled && i.origin.project_id == *project
            });
            if let Some(i) = current {
                plan.warnings.push(format!(
                    "«{}» заменит «{}». Версия {} → {}.",
                    file.filename,
                    i.local.file,
                    clean(&i.origin.version_number, 80),
                    clean(&v.version_number, 80)
                ));
            }
            if v.version_type != "release" {
                plan.warnings.push(format!(
                    "«{}» — предварительная версия ({}).",
                    label(v),
                    v.version_type
                ));
            }
            plan.picks.push(Pick {
                dest,
                version: v.as_ref().clone(),
                file: file.clone(),
                reason: needs[project].reason(),
                replace: current.map(|i| i.local.file.clone()),
            });
        }
        plan.picks
            .sort_by_key(|pick| pick.version.project_id != root);
        for (n, ((project, version), parent)) in optional.into_iter().enumerate() {
            // Optional lookups improve labels only. Failure must not break the plan.
            let name = project
                .as_deref()
                .filter(|_| n < 6)
                .and_then(|id| self.project(id).ok())
                .map(|p| clean(&p.title, 128))
                .filter(|s| !s.is_empty())
                .or_else(|| project.as_deref().filter(|id| key(id)).map(String::from))
                .unwrap_or_else(|| "Дополнение".into());
            let pin = version
                .filter(|s| key(s))
                .map(|s| format!(" (версия {s})"))
                .unwrap_or_default();
            plan.optional.push(format!("{name}{pin} для «{parent}»"));
        }
        Ok(())
    }
}
