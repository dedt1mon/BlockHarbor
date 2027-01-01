//! A plan is computed from immutable Modrinth metadata. No file writes or
//! downloads happen here. Resolve again if the installed set has changed.
use super::api::{Api, Dependency, ModFile, Version};
use super::updates::Channel;
use crate::{
    visual::{Kind, Pick},
    Result,
};
use std::collections::{BTreeMap, BTreeSet, HashMap, VecDeque};
use std::rc::Rc;

#[cfg(test)]
mod tests;

#[derive(Clone, Debug)]
pub(super) struct Installed {
    pub file: String,
    pub enabled: bool,
    pub verified_primary: bool,
    pub version: Version,
}
#[derive(Debug)]
pub(super) struct Choice {
    pub version: Version,
    pub file: ModFile,
    pub reason: String,
    pub replace: Option<String>,
    pub enable: Option<String>,
}
#[derive(Debug, Default)]
pub(super) struct Resolution {
    pub chosen: Vec<Choice>,
    pub graphics: Vec<Pick>,
    pub optional: Vec<String>,
    pub warnings: Vec<String>,
}

const MAX_PROJECTS: usize = 128;
const MAX_EDGES: usize = 2048;
// Bound both network fanout (the solver caches do not refetch
// the same project) and the number of alternative graphs held in memory.
const MAX_PLANS: usize = 24;
const TOO_MANY: &str = "Слишком много зависимостей у выбранного мода.";
const BAD_PIN: &str = "Modrinth вернул версию другого проекта. Установка остановлена.";

/// Evaluate signed publisher metadata with the installer's own dependency
/// solver. This catalog has no HTTP transport and cannot touch an instance.
pub(super) fn available(
    catalog: &dyn Catalog, game: &str, loader: &str, project: &str, pin: &str,
) -> bool {
    Solver::new(catalog, game, loader, &[]).solve(project, pin).is_ok()
}

pub(super) trait Catalog {
    fn list(&self, project: &str, game: &str, loader: &str) -> Result<Vec<Version>>;
    fn one(&self, id: &str) -> Result<Version>;
    fn title(&self, id: &str) -> Option<String>;
    fn graphics(&self, project: &str, game: &str, pin: &str) -> Result<Option<(Kind, Version)>>;
}

struct Native<'a> {
    api: &'a Api,
    work: &'a super::Work<'a>,
    // Most graphs contain only JARs. Scan a graphics directory only if a
    // dependency actually uses it, and only once during the fixed-point pass.
    packs: std::cell::OnceCell<Result<Vec<(bool, Version)>>>,
    shaders: std::cell::OnceCell<Result<Vec<(bool, Version)>>>,
}
impl<'a> Native<'a> {
    fn new(api: &'a Api, work: &'a super::Work<'a>) -> Self {
        Self {
            api,
            work,
            packs: Default::default(),
            shaders: Default::default(),
        }
    }
    fn solver<'b>(&'b self, installed: &'b [Installed], entries: &[super::Entry]) -> Solver<'b> {
        let p = self.work.p;
        let mut solver = Solver::new(self, &p.version, &p.loader, installed);
        // A manually copied library can already supply a required project
        // even when Modrinth cannot identify this hash. Reuse only explicit
        // primary identities from the same allow-list as local diagnostics.
        // Never infer ownership from a filename or from an embedded alias.
        solver.local = entries
            .iter()
            .filter(|e| e.origin.is_none() && e.enabled() && e.error.is_none())
            .flat_map(|e| e.primary())
            .filter(|m| {
                super::diagnose::suitable(m, p)
                    && m.side != "server"
                    && !m.deps.iter().any(|d| {
                        d.kind == "required"
                            && d.id == "minecraft"
                            && super::jar::matches(&p.version, &d.range) == Some(false)
                    })
            })
            .filter_map(|m| super::diagnose::provided_project(&m.id))
            .collect();
        solver
    }
}
impl Catalog for Native<'_> {
    fn graphics(&self, id: &str, game: &str, pin: &str) -> Result<Option<(Kind, Version)>> {
        let p = self.api.project(id)?;
        if p.id != id || p.client_side == "unsupported" {
            return Err(BAD_PIN.into());
        }
        let kind = match p.project_type.as_str() {
            "resourcepack" => Kind::Resource,
            "shader" => Kind::Shader,
            "datapack" => {
                return Err(format!(
                    "Для «{}» выбери мир в разделе «Датапаки».",
                    p.title
                ))
            }
            _ => return Ok(None),
        };
        let cache = match kind {
            Kind::Resource => &self.packs,
            Kind::Shader => &self.shaders,
        };
        let local = cache
            .get_or_init(|| crate::visual::Linked::installed(&self.work.graphics(), kind))
            .as_ref()
            .map_err(Clone::clone)?;
        if let Some((_, v)) = local
            .iter()
            .filter(|(_, v)| {
                v.project_id == id && (pin.is_empty() || pin == v.id) && v.version_type != "alpha"
            })
            .max_by_key(|(enabled, v)| (*enabled, v.version_type == "release", published(v)))
        {
            return Ok(Some((kind, v.clone())));
        }
        let (version, _) = self.api.visual_file(kind, game, id, pin)?;
        Ok(Some((kind, version)))
    }
    fn list(&self, project: &str, game: &str, loader: &str) -> Result<Vec<Version>> {
        self.api.versions(project, game, loader)
    }
    fn one(&self, id: &str) -> Result<Version> {
        self.api.version(id)
    }
    fn title(&self, id: &str) -> Option<String> {
        self.api
            .project(id)
            .ok()
            .filter(|p| p.id == id)
            .map(|p| p.title)
    }
}

pub(super) fn primary(v: &Version) -> Option<&ModFile> {
    let jar = |f: &&ModFile| {
        let name = f.filename.to_ascii_lowercase();
        name.ends_with(".jar")
            && !name.ends_with("-sources.jar")
            && !name.ends_with("-javadoc.jar")
            && crate::safe_part(&f.filename)
    };
    let mut marked = v.files.iter().filter(|f| f.primary);
    if let Some(first) = marked.next() {
        return (marked.next().is_none() && jar(&first)).then_some(first);
    }
    // Older projects may have a single unmarked JAR. Never guess which
    // build to install from two different unmarked binaries.
    let mut candidates = v.files.iter().filter(jar);
    let first = candidates.next()?;
    candidates.next().is_none().then_some(first)
}

fn native(v: &Version, loader: &str) -> bool {
    v.loaders.iter().any(|l| l == loader)
}

fn key(id: &str) -> bool {
    !id.is_empty()
        && id.len() <= 96
        && id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
}

pub(super) fn eligible(v: &Version, game: &str, loader: &str) -> bool {
    key(&v.id)
        && key(&v.project_id)
        && v.dependencies.len() <= MAX_EDGES
        && v.files.len() <= 512
        && v.name.len() <= 4096
        && v.version_number.len() <= 1024
        && v.loaders.len() <= 128
        && v.game_versions.len() <= 4096
        && v.dependencies.iter().all(|d| {
            d.project_id.as_deref().is_none_or(key) && d.version_id.as_deref().is_none_or(key)
        })
        && matches!(v.version_type.as_str(), "release" | "beta" | "alpha")
        && matches!(loader, "fabric" | "forge" | "neoforge")
        && v.game_versions.iter().any(|g| g == game)
        && native(v, loader)
        && primary(v).is_some()
        && v.client_jar()
}

// Treat different UTC offsets and fractional precision as instants,
// never as lexicographically sortable version strings.
pub(super) fn published(v: &Version) -> Option<time::OffsetDateTime> {
    time::OffsetDateTime::parse(
        &v.date_published,
        &time::format_description::well_known::Rfc3339,
    )
    .ok()
}
pub(super) fn newer(v: &Version, installed: &Version) -> bool {
    published(v)
        .zip(published(installed))
        .is_some_and(|(new, old)| new > old)
}

pub(super) fn sorted(mut versions: Vec<Version>, game: &str, loader: &str) -> Vec<Version> {
    versions.retain(|v| eligible(v, game, loader));
    let priority = |v: &Version| match v.version_type.as_str() {
        "release" => 0,
        "beta" => 1,
        _ => 2,
    };
    versions.sort_by_cached_key(|v| (priority(v), std::cmp::Reverse(published(v)), v.id.clone()));
    let mut seen = BTreeSet::new();
    versions.retain(|v| seen.insert(v.id.clone()));
    versions
}

type Selected = BTreeMap<String, Rc<Version>>;
type Needs = BTreeMap<String, Need>;
// An empty pin asks for a compatible dependency, preferring installed versions.
// An update batch always pins every chosen project to its reviewed candidate.
type Roots<'a> = BTreeMap<&'a str, &'a str>;

#[derive(Clone, Copy, PartialEq, Eq)]
enum Intent {
    Catalog,
    Required,
    Updates,
}

#[derive(Default)]
struct Need {
    parents: BTreeSet<String>,
    // Human-readable titles are neither stable nor unique. Keep project
    // identities separately to reach parents of pinned / transitive edges.
    incoming: BTreeSet<String>,
    pins: BTreeMap<String, String>,
}

impl Need {
    fn pin(&mut self, version: &str, title: &str) {
        self.pins
            .entry(version.to_owned())
            .or_insert_with(|| title.to_owned());
    }
    fn reason(&self) -> String {
        if self.parents.is_empty() {
            "Выбранный мод".into()
        } else {
            format!(
                "Требуется для {}",
                self.parents.iter().cloned().collect::<Vec<_>>().join(", ")
            )
        }
    }
}

type GraphicsCache = HashMap<(String, String), Result<Option<(Kind, Rc<Version>)>>>;
struct Solver<'a> {
    catalog: &'a dyn Catalog,
    game: &'a str,
    loader: &'a str,
    installed: &'a [Installed],
    supplied: &'a [Version],
    local: BTreeSet<&'static str>,
    // A verified, typed ZIP is a graph vertex, never a JAR candidate.
    graphics: GraphicsCache,
    update_channel: Option<Channel>,
    exact: HashMap<String, Result<Rc<Version>>>,
    best: HashMap<String, Result<Rc<Version>>>,
    // Only metadata already returned for an unpinned project is eligible
    // for conflict recovery. Do not retry transport, integrity or disk errors.
    alternatives: HashMap<String, Vec<Rc<Version>>>,
    rejected: BTreeSet<(String, String)>,
    unavailable: BTreeSet<String>,
    retry: Vec<(String, String)>,
}

pub(super) fn name(v: &Version) -> &str {
    // Some authors put only a version number in the release title. The
    // JAR basename is more useful then, e.g. waystones-forge-1.20.1-14.1.21.
    let title = v.name.trim();
    if title.is_empty()
        || title.len() > 512
        || title == v.version_number
        || title.as_bytes().first().is_some_and(u8::is_ascii_digit)
    {
        primary(v)
            .map(|file| file.filename.strip_suffix(".jar").unwrap_or(&file.filename))
            .unwrap_or(&v.project_id)
    } else {
        title
    }
}

fn alpha(v: &Version) -> String {
    format!(
        "Для «{}» нужна альфа-версия {}. Выбери её вручную в каталоге и подтверди установку.",
        name(v),
        v.version_number
    )
}

impl<'a> Solver<'a> {
    fn new(
        catalog: &'a dyn Catalog,
        game: &'a str,
        loader: &'a str,
        installed: &'a [Installed],
    ) -> Self {
        Self {
            catalog,
            game,
            loader,
            installed,
            supplied: &[],
            local: BTreeSet::new(),
            graphics: HashMap::new(),
            update_channel: None,
            exact: HashMap::new(),
            best: HashMap::new(),
            alternatives: HashMap::new(),
            unavailable: BTreeSet::new(),
            retry: Vec::new(),
            rejected: BTreeSet::new(),
        }
    }

    fn load(&mut self, pin: &str, project: Option<&str>) -> Result<Rc<Version>> {
        if let Some(v) = self.exact.get(pin) {
            return v.clone();
        }
        if self.exact.len() >= MAX_PROJECTS * 2 {
            return Err(TOO_MANY.into());
        }
        let loaded = self
            .catalog
            .one(pin)
            .or_else(|error| {
                // A filtered version list is also authoritative when the individual
                // endpoint is unavailable. Never substitute the newest version.
                let Some(id) = project else { return Err(error) };
                self.catalog
                    .list(id, self.game, self.loader)
                    .ok()
                    .and_then(|list| list.into_iter().find(|v| v.id == pin))
                    .ok_or(error)
            })
            .and_then(|v| {
                if v.id == pin && !v.project_id.is_empty() {
                    Ok(Rc::new(v))
                } else {
                    Err(BAD_PIN.into())
                }
            });
        self.exact.insert(pin.to_owned(), loaded.clone());
        loaded
    }

    fn latest(&mut self, id: &str) -> Result<Rc<Version>> {
        self.preload(id)?;
        let first = self.best[id].as_ref().map_err(Clone::clone)?;
        std::iter::once(first)
            .chain(self.alternatives.get(id).into_iter().flatten())
            .find(|v| {
                !self
                    .rejected
                    .contains(&(v.project_id.clone(), v.id.clone()))
            })
            .cloned()
            .ok_or_else(|| format!("Нет совместимого выпуска для {id}."))
    }

    fn preload(&mut self, id: &str) -> Result<()> {
        if self.best.contains_key(id) {
            return Ok(());
        }
        if self.best.len() >= MAX_PROJECTS * 2 {
            return Err(TOO_MANY.into());
        }
        let loaded = self
            .catalog
            .list(id, self.game, self.loader)
            .and_then(|list| {
                let mut candidates = sorted(list, self.game, self.loader)
                    .into_iter()
                    .filter(|v| v.project_id == id);
                let v = candidates.next().ok_or_else(|| {
                    self.unavailable.insert(id.into());
                    format!(
                        "Нет подходящего JAR для {id} на Minecraft {} с загрузчиком {}.",
                        self.game, self.loader
                    )
                })?;
                if self.update_channel != Some(Channel::Alpha) && v.version_type == "alpha" {
                    self.unavailable.insert(id.into());
                    return Err(alpha(&v));
                }
                let remaining: Vec<_> = candidates
                    .take_while(|v| {
                        self.update_channel == Some(Channel::Alpha) || v.version_type != "alpha"
                    })
                    .take(7)
                    .map(Rc::new)
                    .collect();
                if !remaining.is_empty() {
                    self.alternatives.insert(id.to_owned(), remaining);
                }
                Ok(Rc::new(v))
            });
        self.best.insert(id.to_owned(), loaded);
        Ok(())
    }

    fn graphic(&mut self, id: &str, pin: &str) -> Result<Option<Rc<Version>>> {
        let identity = (id.to_owned(), pin.to_owned());
        if self.graphics.len() >= MAX_PROJECTS * 2 && !self.graphics.contains_key(&identity) {
            return Err(TOO_MANY.into());
        }
        let entry = self.graphics.entry(identity).or_insert_with(|| {
            let Some((kind, v)) = self.catalog.graphics(id, self.game, pin)? else {
                return Ok(None);
            };
            if (!pin.is_empty() && v.id != pin)
                || v.dependencies.len() > MAX_EDGES
                || !v.dependencies.iter().all(|d| {
                    d.project_id.as_deref().is_none_or(key)
                        && d.version_id.as_deref().is_none_or(key)
                })
                || super::api::visual::archive(kind, self.game, id, &v).is_none()
            {
                return Err(BAD_PIN.into());
            }
            if v.version_type == "alpha" {
                return Err(alpha(&v));
            }
            Ok(Some((kind, Rc::new(v))))
        });
        Ok(entry.clone()?.map(|(_, v)| v))
    }

    fn choose(
        &mut self,
        id: &str,
        need: &Need,
        intent: Intent,
        root: Option<&str>,
    ) -> Result<Rc<Version>> {
        let manual = intent == Intent::Catalog && root.is_some();
        let allow_alpha = self.update_channel == Some(Channel::Alpha)
            || manual && root.is_some_and(|pin| !pin.is_empty());
        let mut pins = need.pins.iter();
        let pin = pins.next();
        if let (Some((a, left)), Some((b, right))) = (pin, pins.next()) {
            return Err(format!(
                "Конфликт версий {id}. Для «{left}» нужна версия {a}, для «{right}» нужна {b}."
            ));
        }
        let pin = pin.map(|(p, _)| p.as_str());
        // A ZIP graph already selected its owner and other reachable ZIPs.
        // Cut the back edge here, while still keeping the anchor in conflict
        // checks. This terminates ZIP -> JAR -> ZIP cycles without recursion.
        if let Some(v) = self.supplied.iter().find(|v| v.project_id == id) {
            if pin.is_some_and(|p| p != v.id) {
                return Err(format!(
                    "Нужна другая версия обязательного пакета «{}».",
                    name(v)
                ));
            }
            let mut anchor = v.clone();
            anchor.dependencies.clear();
            return Ok(Rc::new(anchor));
        }
        let present = self.installed.iter().filter(|i| i.version.project_id == id);
        let mut enabled = present.clone().filter(|i| i.enabled);
        let current = enabled.next();
        if let (Some(a), Some(b)) = (current, enabled.next()) {
            // Reuse an already satisfied edge only. A matching project or
            // release label alone cannot authorize replacing one of several
            // copies, activating a disabled one or ignoring a conflicting pin.
            if !manual && intent != Intent::Updates
                && pin.is_none_or(|pin| pin == a.version.id)
                && primary(&a.version).is_some_and(|first| {
                    present.clone().filter(|i| i.enabled).all(|i| {
                        i.verified_primary && i.version.id == a.version.id
                            && eligible(&i.version, self.game, self.loader)
                            && primary(&i.version).is_some_and(|file| {
                                file.size == first.size
                                    && file.sha512.eq_ignore_ascii_case(&first.sha512)
                            })
                    })
                })
            {
                return Ok(Rc::new(a.version.clone()));
            }
            return Err(format!("Уже включены два файла одного проекта. Отключи один из них перед установкой. Файлы «{}» и «{}».", a.file,b.file));
        }
        // Use the exact metadata chosen in this batch even if a disabled
        // copy exists locally. Never reselect a root from the network.
        if intent == Intent::Updates {
            if let Some(version) = root {
                return self.exact.get(version).cloned().ok_or(BAD_PIN)?;
            }
        }
        let fits = |i: &&Installed| {
            eligible(&i.version, self.game, self.loader) && pin.is_none_or(|p| p == i.version.id)
        };
        // Preserve the active dependency when it satisfies every incoming
        // requirement. A disabled duplicate must never outrank the active one.
        if !manual || pin.is_some() {
            if let Some(i) = current.filter(fits) {
                return Ok(Rc::new(i.version.clone()));
            }
            // An installed dependency is not permission to change it.
            // In particular a required pin might silently downgrade a mod
            // the player deliberately left out of the selected updates.
            if let Some(i) = current.filter(|_| intent == Intent::Updates) {
                let required =
                    pin.map_or_else(|| "совместимая версия".into(), |v| format!("версия {v}"));
                return Err(format!("Для «{}» нужна {required}. Добавь этот мод в обновление или подбери версию вручную.", name(&i.version)));
            }
            if let Some(i) = present
                .filter(fits)
                .filter(|i| {
                    pin.is_some()
                        || !self
                            .rejected
                            .contains(&(i.version.project_id.clone(), i.version.id.clone()))
                })
                .filter(|i| {
                    !i.enabled
                        && (i.version.version_type != "alpha" || allow_alpha)
                        && self
                            .update_channel
                            .is_none_or(|channel| channel.accepts(&i.version.version_type))
                })
                .max_by_key(|i| {
                    (
                        native(&i.version, self.loader),
                        i.version.version_type == "release",
                        published(&i.version),
                    )
                })
            {
                return Ok(Rc::new(i.version.clone()));
            }
        }
        let candidate = match pin {
            Some(p) => self.load(p, Some(id)),
            None => self.latest(id),
        };
        // Most vertices are JARs. Only try the ZIP endpoint for a dependency
        // without a matching JAR. Preserve the original failure if it is a mod.
        if !manual && candidate.as_ref().map_or(true, |v| primary(v).is_none()) {
            if let Some(graphic) = self.graphic(id, pin.unwrap_or_default())? {
                return Ok(graphic);
            }
        }
        let v = candidate?;
        if v.project_id != id {
            return Err(BAD_PIN.into());
        }
        if !eligible(&v, self.game, self.loader) {
            return Err(format!(
                "Для «{}» нет совместимого JAR на Minecraft {} с загрузчиком {}.",
                name(&v),
                self.game,
                self.loader
            ));
        }
        if !allow_alpha && v.version_type == "alpha" {
            return Err(alpha(&v));
        }
        if let Some(i) = current {
            if pin.is_none() && published(&v) < published(&i.version) {
                return Err(format!(
                    "Версия {} старше установленной {}. Для возврата к ней выбери её вручную.",
                    v.version_number, i.version.version_number
                ));
            }
        }
        Ok(v)
    }

    fn pin_owner(&mut self, pin: &str) -> Result<String> {
        if let Some(i) = self.installed.iter().find(|i| i.version.id == pin) {
            return Ok(i.version.project_id.clone());
        }
        Ok(self.load(pin, None)?.project_id.clone())
    }

    fn requirements(&mut self, selected: &Selected, roots: &Roots<'_>) -> Result<Needs> {
        let mut needs = Needs::new();
        let mut queue = VecDeque::new();
        // Seed all roots before traversal. Their outgoing edges supersede
        // the previous versions' pins in one pass, including mutual pins.
        for (&root, &pin) in roots {
            let request = needs.entry(root.into()).or_default();
            if !pin.is_empty() {
                let title = self
                    .exact
                    .get(pin)
                    .and_then(|v| v.as_deref().ok())
                    .map_or("Выбранный мод", name);
                request.pin(pin, title);
            }
            queue.push_back(root.to_owned());
        }
        // Traverse only nodes that are still reachable from the original
        // requests. A replaced dependency can leave an entire orphan cycle.
        let mut edges = 0;
        while let Some(parent) = queue.pop_front() {
            let Some(v) = selected.get(&parent) else {
                continue;
            };
            edges += v.dependencies.len();
            if edges > MAX_EDGES {
                return Err(TOO_MANY.into());
            }
            for d in v
                .dependencies
                .iter()
                .filter(|d| d.dependency_type == "required")
            {
                let pin = d.version_id.as_deref();
                let id = match (&d.project_id, pin) {
                    (Some(id), _) if !id.is_empty() => id.clone(),
                    (None, Some(pin)) => self.pin_owner(pin)?,
                    _ => {
                        return Err(format!(
                            "У «{}» не указан идентификатор обязательной зависимости. Подбери её вручную.",
                            name(v)
                        ))
                    }
                };
                if pin.is_none()
                    && self.local.contains(id.as_str())
                    && !roots.contains_key(id.as_str())
                {
                    continue;
                }
                if !needs.contains_key(&id) {
                    if needs.len() >= MAX_PROJECTS {
                        return Err(TOO_MANY.into());
                    }
                    queue.push_back(id.clone());
                }
                let req = needs.entry(id).or_default();
                req.parents.insert(name(v).into());
                req.incoming.insert(parent.clone());
                if let Some(pin) = pin {
                    req.pin(pin, name(v));
                }
            }
        }
        // A project outside the new graph can pin a dependency we are about
        // to update. Ignore its unrelated edges and old versions being replaced.
        for i in self.installed {
            if !i.enabled || needs.contains_key(&i.version.project_id) {
                continue;
            }
            for d in i
                .version
                .dependencies
                .iter()
                .filter(|d| d.dependency_type == "required")
            {
                let Some(pin) = d.version_id.as_deref() else {
                    continue;
                };
                let id = d.project_id.clone().or_else(|| self.pin_owner(pin).ok());
                // Let each newly selected version contribute its own edges
                // first. The active project owning this pin may itself be
                // replaced in the same plan, e.g. a two-project cycle.
                if let Some(n) = id
                    .filter(|id| selected.contains_key(id))
                    .and_then(|id| needs.get_mut(&id))
                {
                    n.pin(pin, name(&i.version));
                }
            }
        }
        Ok(needs)
    }

    fn solve(self, root: &str, pin: &str) -> Result<Resolution> {
        self.run(root, pin, true)
    }

    fn run(self, root: &str, pin: &str, manual: bool) -> Result<Resolution> {
        if !key(root) || (!pin.is_empty() && !key(pin)) {
            return Err("Некорректный идентификатор мода Modrinth.".into());
        }
        let intent = if manual {
            Intent::Catalog
        } else {
            Intent::Required
        };
        self.graph(&Roots::from([(root, pin)]), intent)
    }

    fn batch(mut self, versions: &[Version]) -> Result<Resolution> {
        if versions.is_empty() {
            return Err("Выбери хотя бы одно обновление мода.".into());
        }
        if versions.len() > MAX_PROJECTS {
            return Err("Выбери до 128 модов для одного обновления.".into());
        }
        let mut roots = Roots::new();
        for v in versions {
            if !eligible(v, self.game, self.loader) {
                return Err(
                    "Выбранный выпуск не подходит этой сборке. Проверь обновления ещё раз.".into(),
                );
            }
            if !self
                .update_channel
                .unwrap_or(Channel::Beta)
                .accepts(&v.version_type)
            {
                if v.version_type != "alpha" {
                    return Err("Выбранный выпуск не соответствует каналу обновлений.".into());
                }
                return Err(alpha(v));
            }
            let mut active = self
                .installed
                .iter()
                .filter(|i| i.enabled && i.version.project_id == v.project_id);
            let current = active
                .next()
                .ok_or("Мод удалён или отключён. Проверь обновления ещё раз.")?;
            if active.next().is_some() || roots.insert(&v.project_id, &v.id).is_some() {
                return Err(format!(
                    "Для «{}» найдено несколько файлов. Выбери один выпуск проекта.",
                    name(v)
                ));
            }
            if current.version.id == v.id || !newer(v, &current.version) {
                return Err(format!("Для «{}» не удалось подтвердить, что выпуск новее установленного. Проверь обновления ещё раз.", name(v)));
            }
            if self
                .installed
                .iter()
                .any(|i| i.version.id == v.id && i.version.project_id != v.project_id)
                || self
                    .exact
                    .insert(v.id.clone(), Ok(Rc::new(v.clone())))
                    .is_some()
            {
                return Err(BAD_PIN.into());
            }
        }
        self.graph(&roots, Intent::Updates)
    }

    fn graph(mut self, roots: &Roots<'_>, intent: Intent) -> Result<Resolution> {
        // Rebuild all requirements from the roots for each branch. Trying
        // a different parent may make the *latest* child valid again, so
        // candidate lists must remain immutable across failed branches.
        let mut pending = VecDeque::from([BTreeSet::new()]);
        let mut seen = BTreeSet::from([BTreeSet::new()]);
        let mut original = None;
        while let Some(rejected) = pending.pop_front() {
            self.rejected = rejected;
            match self.attempt(roots, intent) {
                Ok(plan) => return Ok(plan),
                Err(error) => {
                    original.get_or_insert(error);
                    if intent == Intent::Updates {
                        break;
                    }
                    for pair in self.retry.drain(..) {
                        if seen.len() >= MAX_PLANS {
                            break;
                        }
                        let mut next = self.rejected.clone();
                        next.insert(pair);
                        if seen.insert(next.clone()) {
                            pending.push_back(next);
                        }
                    }
                }
            }
        }
        Err(original.unwrap_or_else(|| TOO_MANY.into()))
    }

    fn alternatives_for(
        &mut self,
        selected: &Selected,
        needs: &Needs,
        roots: &Roots<'_>,
        conflicts: &[&str],
    ) {
        // Prefer moving an automatic dependency before a root. A pinned
        // child itself never moves. An automatic parent may have a valid
        // older release with a different pin, even several levels up.
        let mut queue = VecDeque::from(conflicts.to_vec());
        let mut visited = BTreeSet::new();
        while let Some(id) = queue.pop_front() {
            if !visited.insert(id) {
                continue;
            }
            let Some(need) = needs.get(id) else { continue };
            queue.extend(need.incoming.iter().map(String::as_str));
            let Some(v) = selected.get(id) else { continue };
            if !need.pins.is_empty()
                || self
                    .installed
                    .iter()
                    .any(|i| i.enabled && i.version.project_id == id)
                || self.supplied.iter().any(|s| s.project_id == id)
            {
                continue;
            }
            // Disabled copies are preferred, not mandatory. If they
            // conflict, try another disabled copy or an eligible release.
            let inactive = self
                .installed
                .iter()
                .any(|i| !i.enabled && i.version.project_id == id && i.version.id == v.id);
            let has_alternative = self.alternatives.get(id).is_some_and(|list| {
                list.iter().any(|a| {
                    a.id != v.id && !self.rejected.contains(&(id.to_owned(), a.id.clone()))
                })
            });
            if inactive || has_alternative {
                self.retry.push((id.to_owned(), v.id.clone()));
            }
        }
        self.retry
            .sort_by_key(|(id, _)| roots.contains_key(id.as_str()));
    }

    fn attempt(&mut self, roots: &Roots<'_>, intent: Intent) -> Result<Resolution> {
        let mut selected = Selected::new();
        let mut seen = BTreeSet::new();
        for _ in 0..=MAX_PROJECTS * 2 {
            self.retry.clear();
            let needs = self.requirements(&selected, roots)?;
            let mut next = Selected::new();
            let mut error = None;
            // Recompute constraints from the selected versions, instead of
            // accumulating stale pins if an unpinned parent is later replaced.
            for (id, need) in &needs {
                match self.choose(id, need, intent, roots.get(id.as_str()).copied()) {
                    Ok(v) => {
                        next.insert(id.clone(), v);
                    }
                    Err(e) => {
                        let pin_mismatch = need.pins.len() > 1
                            || need.pins.keys().any(|pin| {
                                self.exact.get(pin).is_some_and(|r| {
                                    r.as_ref().is_ok_and(|v| {
                                        v.project_id == *id
                                            && (!eligible(v, self.game, self.loader)
                                                || v.version_type == "alpha")
                                    })
                                })
                            });
                        if error.is_none()
                            && (pin_mismatch
                                || (need.pins.is_empty() && self.unavailable.contains(id)))
                        {
                            self.alternatives_for(&selected, &needs, roots, &[id]);
                        }
                        error.get_or_insert_with(|| {
                            if need.parents.is_empty() {
                                e
                            } else {
                                format!("{} · {e}", need.reason())
                            }
                        });
                        if let Some(old) = selected.get(id) {
                            next.insert(id.clone(), old.clone());
                        }
                    }
                }
            }
            let signature = |graph: &Selected| {
                graph
                    .iter()
                    .map(|(k, v)| (k.clone(), v.id.clone()))
                    .collect::<Vec<_>>()
            };
            let state = signature(&next);
            if state == signature(&selected) {
                if let Some(error) = error {
                    return Err(error);
                }
                return self.plan(roots, selected, needs, intent);
            }
            if !seen.insert(state) {
                break;
            }
            selected = next;
        }
        Err(
            "Конфликт зависимостей. Закреплённые версии модов требуют взаимоисключающих изменений."
                .into(),
        )
    }

    fn plan(
        &mut self,
        roots: &Roots<'_>,
        selected: Selected,
        needs: Needs,
        intent: Intent,
    ) -> Result<Resolution> {
        let active = self
            .installed
            .iter()
            .filter(|i| i.enabled && !selected.contains_key(&i.version.project_id))
            .map(|i| &i.version)
            .chain(selected.values().map(Rc::as_ref))
            .collect::<Vec<_>>();
        // Keep separate lookups for project, exact version and both. This
        // also covers a pre-existing duplicate with an incompatible pin.
        let mut lookup = BTreeMap::new();
        for &v in &active {
            let project = Some(v.project_id.as_str());
            let version = Some(v.id.as_str());
            lookup.insert((project, version), v);
            lookup.insert((project, None), v);
            lookup.insert((None, version), v);
        }
        let target = |d: &Dependency| {
            lookup
                .get(&(d.project_id.as_deref(), d.version_id.as_deref()))
                .copied()
        };
        for v in active {
            for dep in v
                .dependencies
                .iter()
                .filter(|d| d.dependency_type == "incompatible")
            {
                if let Some(other) = target(dep) {
                    if selected.contains_key(&v.project_id)
                        || selected.contains_key(&other.project_id)
                    {
                        self.alternatives_for(
                            &selected,
                            &needs,
                            roots,
                            &[&v.project_id, &other.project_id],
                        );
                        return Err(format!(
                            "«{}» и «{}» несовместимы по данным Modrinth. Сначала отключи конфликтующий мод или выбери другую версию.",
                            name(v),name(other)
                        ));
                    }
                }
            }
        }

        let mut out = Resolution::default();
        let mut optional = BTreeMap::new();
        for (id, v) in &selected {
            for dep in v
                .dependencies
                .iter()
                .filter(|d| d.dependency_type == "optional")
            {
                if target(dep).is_none() {
                    let key = (dep.project_id.clone(), dep.version_id.clone());
                    optional.entry(key).or_insert_with(|| name(v));
                }
            }
            if self
                .supplied
                .iter()
                .any(|a| a.project_id == *id && a.id == v.id)
            {
                continue;
            }
            if let Some((kind, _)) = self
                .graphics
                .values()
                .filter_map(|row| row.as_ref().ok()?.as_ref())
                .find(|(_, g)| g.id == v.id && g.project_id == *id)
            {
                let file = super::api::visual::archive(*kind, self.game, id, v).ok_or(BAD_PIN)?;
                out.graphics.push(Pick {
                    dest: (*kind).into(),
                    version: v.as_ref().clone(),
                    file: file.clone(),
                    reason: needs[id].reason(),
                    replace: None,
                });
                continue;
            }
            let mut same = self
                .installed
                .iter()
                .filter(|i| i.version.project_id == *id);
            let current = same.clone().find(|i| i.enabled);
            if current.is_some_and(|i| i.version.id == v.id) {
                continue;
            }
            let enable = same
                .find(|i| !i.enabled && i.version.id == v.id)
                .map(|i| i.file.clone());
            let replace = current.map(|i| i.file.clone());
            // The batch preview already lists old and new versions side by side.
            if let Some(i) = current.filter(|_| intent != Intent::Updates) {
                out.warnings.push(format!(
                    "«{}» заменит «{}». Версия {} → {}.",
                    name(v),
                    i.file,
                    i.version.version_number,
                    v.version_number
                ));
            }
            if v.version_type != "release" {
                out.warnings.push(format!(
                    "«{}» — предварительная версия ({}).",
                    name(v),
                    v.version_type
                ));
            }
            let reason = if roots.contains_key(id.as_str()) {
                match intent {
                    Intent::Catalog => "Выбранный мод".into(),
                    Intent::Required => "Обязательная зависимость".into(),
                    Intent::Updates => "Выбрано для обновления".into(),
                }
            } else {
                needs[id].reason()
            };
            out.chosen.push(Choice {
                version: v.as_ref().clone(),
                file: primary(v).ok_or("У мода нет основного файла JAR.")?.clone(),
                reason,
                replace,
                enable,
            });
        }
        out.chosen
            .sort_by_key(|c| !roots.contains_key(c.version.project_id.as_str()));
        // Optional edges do not install anything and cannot prevent a plan if
        // the descriptive metadata is absent or the network is unavailable.
        for (index, ((project, version), parent)) in optional.into_iter().enumerate() {
            let title = project
                .as_deref()
                .filter(|_| index < 8)
                .and_then(|id| self.catalog.title(id))
                .or(project)
                .unwrap_or_else(|| "Дополнение".into());
            let detail = version
                .map(|v| format!(" (версия {v})"))
                .unwrap_or_default();
            out.optional.push(format!("{title}{detail} для «{parent}»"));
        }
        Ok(out)
    }
}

pub(super) fn resolve(
    api: &Api,
    work: &super::Work<'_>,
    project: &str,
    version: &str,
    installed: &[Installed],
    entries: &[super::Entry],
) -> Result<Resolution> {
    Native::new(api, work)
        .solver(installed, entries)
        .solve(project, version)
}

/// A synthetic root from a JAR descriptor or a repair is not manual consent
/// to use an alpha release, even if its parent pins an exact version.
pub(super) fn required(
    api: &Api,
    work: &super::Work<'_>,
    project: &str,
    version: &str,
    installed: &[Installed],
    entries: &[super::Entry],
) -> Result<Resolution> {
    Native::new(api, work)
        .solver(installed, entries)
        .run(project, version, false)
}

/// Resolve all requested replacements against a single projected graph.
/// Roots are trusted native records captured by the update check.
pub(super) fn updates(
    api: &Api,
    work: &super::Work<'_>,
    roots: &[Version],
    installed: &[Installed],
    entries: &[super::Entry],
    channel: Channel,
) -> Result<Resolution> {
    let native = Native::new(api, work);
    let mut solver = native.solver(installed, entries);
    solver.update_channel = Some(channel);
    solver.batch(roots)
}

/// Merge all mandatory JAR requests from the ZIP graph before downloading.
/// This includes late and transitive pins from different parent packs.
pub(super) fn required_batch(
    api: &Api,
    work: &super::Work<'_>,
    roots: &BTreeMap<String, String>,
    installed: &[Installed],
    entries: &[super::Entry],
    supplied: &[Version],
) -> Result<Resolution> {
    if roots.is_empty()
        || roots.len() > MAX_PROJECTS
        || roots
            .iter()
            .any(|(id, pin)| !key(id) || (!pin.is_empty() && !key(pin)))
    {
        return Err("Некорректный список обязательных модов.".into());
    }
    let roots = roots
        .iter()
        .map(|(k, v)| (k.as_str(), v.as_str()))
        .collect();
    let native = Native::new(api, work);
    let mut solver = native.solver(installed, entries);
    solver.supplied = supplied;
    solver.graph(&roots, Intent::Required)
}
