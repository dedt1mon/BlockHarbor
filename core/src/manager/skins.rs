//! Local wardrobes. Holding the wardrobe lock
//! serializes changes with session creation. The Steam child only receives
//! compact textures and an isolated room cache, never wardrobe paths.
mod defaults;
mod ingame;
pub(super) use ingame::menu_version;
mod hd;
mod io;
mod projection;
mod store;
#[cfg(test)]
mod tests;

use super::{profiles, render, Manager, Player, Profile, Result};
use base64::{engine::general_purpose::STANDARD, Engine};
use bh_skin::{digest, legacy, Model};
pub(super) use projection::Projection;
use serde::Deserialize;
use serde_json::{json, Value};
use std::sync::MutexGuard;
pub(super) use store::Wardrobe;
const MAX_ITEMS: usize = 4096; // resource guard on untrusted local indexes
const NO_BRIDGE: &str = "Не удалось подключить скины игроков к этому окну Minecraft.";
const STALE: &str = "Профиль изменился. Открой гардероб заново.";
const BUSY: &str = "Дождись завершения операции или выйди из игры.";
const CLEANUP: &str = "Не удалось удалить все временные скины участников. Закрой игру и снова открой «Скины». Если это не помогло, проверь папку CustomSkinLoader в сборке.";
const UNAVAILABLE: &str =
    "Для скинов нужен локальный профиль и совместимая версия Fabric, Forge или NeoForge.";

// Keep in sync with LegacySkins.mapping and Skins1201. Unknown builds
// still use the per-process Vanilla resource pack for the local player.
pub(super) fn widget_version(version: &str) -> bool {
    include_str!("coop/chat/skins.tsv")
        .lines()
        .any(|row| row.split_once('\t').is_some_and(|(v, _)| v == version))
        || matches!(
            version,
            "1.8"
                | "1.8.1"
                | "1.8.2"
                | "1.8.3"
                | "1.8.4"
                | "1.8.5"
                | "1.8.6"
                | "1.8.7"
                | "1.8.8"
                | "1.8.9"
                | "1.9"
                | "1.9.1"
                | "1.9.2"
                | "1.9.3"
                | "1.9.4"
                | "1.10"
                | "1.10.1"
                | "1.10.2"
                | "1.11"
                | "1.11.1"
                | "1.11.2"
                | "1.12"
                | "1.12.1"
                | "1.12.2"
                | "26.1"
                | "26.1.1"
                | "26.1.2"
                | "26.2"
                | "26.3"
                | "26.4"
                | "26.4.1"
        )
}

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "camelCase", deny_unknown_fields)]
pub enum Op {
    Status {},
    StandardSkins {},
    DefaultModel {
        account: String,
        model: Model,
    },
    WardrobePreview {
        account: String,
        id: String,
    },
    CapePreview {
        account: String,
        #[serde(rename = "detailId")]
        detail_id: String,
    },
    PickWear {
        account: String,
        model: Model,
    },
    DropWear {
        account: String,
        name: String,
        png: String,
        model: Model,
    },
    WearModel {
        account: String,
        id: String,
        model: Model,
    },
    Pick {},
    PickCape {
        account: String,
    },
    SetCape {
        account: String,
        png: Value,
    },
    ResetAppearance {
        account: String,
    },
    Input {
        png: String,
        name: String,
    },
    Add {
        account: String,
        name: String,
        png: String,
        model: Model,
    },
    Wear {
        account: String,
        name: String,
        png: String,
        model: Model,
    },
    Keep {
        account: String,
        id: String,
        name: String,
    },
    Unlist {
        account: String,
        id: String,
    },
    Edit {
        account: String,
        id: String,
        name: String,
        model: Model,
    },
    Select {
        account: String,
        id: Option<String>,
    },
    Delete {
        account: String,
        id: String,
    },
    Export {
        account: String,
        id: String,
    },
    Render {
        account: String,
        instance: String,
        enable: bool,
    },
}
pub(super) struct ProfileKey {
    account: String,
    name: String,
}
impl ProfileKey {
    fn read(m: &Manager) -> Result<Self> {
        let player = Player::read(&m.data, m.recommended_mb)?;
        Ok(Self::local(&player))
    }
    fn local(player: &Player) -> Self {
        Self {
            account: digest(format!("local-{}", player.uuid()).as_bytes()),
            name: player.nickname.clone(),
        }
    }
}
/// Load an explicitly local wardrobe without consulting the signed-in account.
/// The 3.x importer only writes to an unpublished staging tree.
pub(super) fn local_wardrobe(data: &std::path::Path, player: &Player) -> Result<Wardrobe> {
    Wardrobe::load(data, ProfileKey::local(player))
}
fn validation_error(s: String) -> String {
    match s.as_str() {
        "SKIN_TOO_LARGE" => "Размер скина больше 32 МиБ.",
        "SKIN_DIMENSIONS" => "Нужна развёртка скина шириной 16–2048 пикселей. Квадратная подходит для Classic и Slim, 2:1 только для Classic.",
        "ANIMATED_SKIN" => "Выбери статичный PNG без анимации.",
        _ => "Не удалось прочитать скин. Выбери статичный PNG либо несжатый BMP или TGA до 2048×2048.",
    }
    .into()
}
fn candidate(name: &str, imported: &bh_skin::Imported) -> Value {
    let png = &imported.canonical;
    let mut value = json!({"name":store::suggestion(name),"model":Model::Classic,
        "legacy":legacy(png),"png":STANDARD.encode(png),"hash":digest(png)});
    value["detail"] = imported.preview.as_ref()
        .map(|p| Value::String(STANDARD.encode(p))).unwrap_or(Value::Null);
    value
}
impl Manager {
    pub(super) fn wardrobe_lock(&self) -> MutexGuard<'_, ()> {
        self.wardrobe.lock().unwrap_or_else(|e| e.into_inner())
    }
    fn wardrobe(&self, expected: Option<&str>) -> Result<Wardrobe> {
        let key = ProfileKey::read(self)?;
        if expected.is_some_and(|s| s != key.account) {
            return Err(STALE.into());
        }
        Wardrobe::load(&self.data, key)
    }
    pub(super) fn room_skins(&self, p: &Profile) -> (Value, Projection) {
        match self.wardrobe(None) {
            Ok(mut w) => {
                w.exchange_in_room();
                Projection::room(self, p, &w)
            }
            Err(_) => (
                json!({"nick":"","skin":null,"receive":false}),
                Projection::default(),
            ),
        }
    }
    // Secondary slots must never replace the primary Steam bridge or
    // write a shared Steve/Alex resource. Their lease lives with that JVM.
    pub(super) fn prepare_window_skin(
        &self,
        root: &std::path::Path,
        channel: Option<&super::coop::chat::Lease>,
    ) -> Result<Option<String>> {
        render::remove_stale(root)?;
        let publish = || -> Result<()> {
            let _lock = self.wardrobe_lock();
            let w = self.wardrobe(None)?;
            if let Some((png, model)) = w.active()? {
                let lease = channel.ok_or(NO_BRIDGE)?;
                let cape = w.cape().ok().flatten();
                let mut hd = hd::Details::selected(&w, &png, cape.as_deref(), false);
                hd.target(model,true);
                hd.solo();
                render::legacy_skins(
                    lease.skin_dir(),
                    &[render::Texture {
                        nick: &w.key.name,
                        png: &png,
                        cape: cape.as_deref(),
                        hd_skin: hd.get(0),
                        hd_cape: hd.get(1),
                        model,
                    }],
                )?;
            }
            Ok(())
        };
        Ok(publish()
            .err()
            .map(|e| format!("Скины BlockHarbor недоступны. {e}")))
    }
    pub(super) fn prepare_skins(
        &self,
        ctx: &crate::Ctx,
        p: &Profile,
        root: &std::path::Path,
        main: bool,
    ) -> Result<(Option<render::Lease>, Option<String>)> {
        // Reclaim a verified temporary JAR after a previous process interruption.
        // Never consult another window's game directory here.
        render::remove_stale(root)?;
        let vanilla = p.loader == "vanilla" && render::supports_vanilla(&p.version);
        let direct = main && projection::mapped_player(p) && render::direct_available(root)
            && self.chat_for(&p.id).is_some_and(|c| c.enable_direct_player().is_ok());
        if !vanilla && !direct && !projection::allowed(p) {
            return Ok((None, None));
        }
        let attach = || -> Result<Option<render::Lease>> {
            let w = {
                let _lock = self.wardrobe_lock();
                self.wardrobe(None)?
            };
            if !bh_skin::valid_nick(&w.key.name) {
                return Ok(None);
            }
            if w.is_default() {
                defaults::installed(&self.data, &p.version);
            }
            let active = w.active()?;
            if vanilla || direct {
                if main && (direct || projection::widget(p)) {
                    let _lock = self.wardrobe_lock();
                    let mut w = self.wardrobe(Some(&w.key.account))?;
                    let mut display = Projection::new(self, p, &w);
                    if display.attached() {
                        display.prepare()?;
                        let mut bridge = self.bridge_for(&p.id);
                        if bridge.using_profile(&p.id) {
                            w.exchange_in_room();
                            display.change(&w);
                            bridge.refresh_skins(&p.id, display)?;
                        }
                        return Ok(None);
                    }
                }
                let Some((png, model)) = active else {
                    return Ok(None);
                };
                if direct || projection::widget(p) {
                    // Never fall back to a global default skin for a supported
                    // client when this session's private channel is unavailable.
                    return Err(NO_BRIDGE.into());
                }
                let player = Player::read(&self.data, self.recommended_mb)?;
                if player.nickname != w.key.name {
                    return Err(STALE.into());
                }
                ctx.check()?;
                return render::begin_vanilla(root, &p.version, &player.uuid(), &png, model)
                    .map(Some);
            }
            if !crate::safe_part(&w.key.name)
                || active.is_none() && !(main && self.bridge().connected())
            {
                return Ok(None);
            }
            ctx.progress("Подготавливаем скины игроков", 0, 0);
            let lease = render::begin(root, self)?;
            ctx.check()?;
            let _lock = self.wardrobe_lock();
            let mut w = self.wardrobe(Some(&w.key.account))?;
            projection::Projection::solo(&w, root)?;
            if main {
                let mut bridge = self.bridge_for(&p.id);
                if bridge.in_room() {
                    w.exchange_in_room();
                    bridge.refresh_skins(&p.id, Projection::new(self, p, &w))?;
                }
            }
            Ok(Some(lease))
        };
        match attach() {
            Ok(lease) => Ok((lease, None)),
            Err(e) => {
                ctx.check()?;
                Ok((None, Some(format!("Скины BlockHarbor недоступны. {e}"))))
            }
        }
    }
    pub(super) fn clear_solo(&self, id: &str) {
        let _lock = self.wardrobe_lock();
        if !self.bridge().using_profile(id) {
            let _ = render::update(&self.data.join("instances").join(id), &[]);
        }
    }
    pub fn skins(&self, op: Op) -> Result<Value> {
        self.apply_skins(op, None)
    }
    fn apply_skins(&self, op: Op, revision: Option<u64>) -> Result<Value> {
        // Do not hold a game or wardrobe lock while the native picker is open.
        // Validate account ownership after the picker returns, even on cancel.
        // A selected HD sheet never needs to make a round trip through
        // WebView. Drop, chooser and wardrobe imports share one validator.
        // Consume raw input before locking the game and writing any files.
        enum Prepared {
            Skin(String, String, Model, bh_skin::Imported, bool),
            Cape(String, Option<bh_skin::Imported>),
            Cancelled(String),
            Other(Op),
        }
        let action = match op {
            Op::StandardSkins {} => return Ok(defaults::preview(&self.data)),
            Op::Pick {} => return io::pick(),
            Op::Input { png, name } => {
                let image = bh_skin::local_base64(&png, false).map_err(validation_error)?;
                return Ok(candidate(&name, &image));
            }
            Op::WardrobePreview { account, id } => {
                let _gate = self.wardrobe_lock();
                return self.wardrobe(Some(&account))?.portrait(&id);
            }
            Op::CapePreview { account, detail_id } => {
                let _gate = self.wardrobe_lock();
                return self.wardrobe(Some(&account))?.cape_preview(&detail_id);
            }
            Op::PickCape { account } => match io::pick_cape()? {
                Some(image) => Prepared::Cape(account, Some(image)),
                None => Prepared::Cancelled(account),
            },
            Op::SetCape { account, png } => {
                let image = match png {
                    Value::Null => None,
                    Value::String(raw) => Some(bh_skin::local_base64(&raw, true).map_err(|_| store::CAPE_FORMAT)?),
                    _ => return Err(store::CAPE_FORMAT.into()),
                };
                Prepared::Cape(account, image)
            }
            Op::PickWear { account, model } => match io::pick_wear()? {
                Some((name, image)) => {
                    let shape = if legacy(&image.canonical) { Model::Classic } else { model };
                    Prepared::Skin(account, name, shape, image, true)
                }
                None => Prepared::Cancelled(account),
            },
            Op::DropWear { account, name, model, png } => {
                let image = bh_skin::local_base64(&png, false).map_err(validation_error)?;
                let shape = if legacy(&image.canonical) { Model::Classic } else { model };
                Prepared::Skin(account, store::suggestion(&name), shape, image, true)
            }
            Op::Add { account, name, model, png } => {
                let image = bh_skin::local_base64(&png, false).map_err(validation_error)?;
                Prepared::Skin(account, name, model, image, false)
            }
            Op::Wear { account, name, model, png } => {
                let image = bh_skin::local_base64(&png, false).map_err(validation_error)?;
                Prepared::Skin(account, name, model, image, true)
            }
            other => Prepared::Other(other),
        };
        let expected = match &action {
            Prepared::Skin(account, ..) | Prepared::Cape(account, _) | Prepared::Cancelled(account)
                => Some(account.as_str()),
            Prepared::Other(Op::Status {}) => None,
            Prepared::Other(
                Op::ResetAppearance { account }
                | Op::DefaultModel { account, .. }
                | Op::WearModel { account, .. }
                | Op::Keep { account, .. }
                | Op::Unlist { account, .. }
                | Op::Edit { account, .. }
                | Op::Select { account, .. }
                | Op::Delete { account, .. }
                | Op::Export { account, .. }
                | Op::Render { account, .. }
            ) => Some(account.as_str()),
            _ => return Err(STALE.into()),
        };
        // Same lock order as launch/profile changes. No locks across dialogs.
        let job = self.job();
        if job.running && !job.background_download() && !matches!(action, Prepared::Other(Op::Status {})) {
            return Err(BUSY.into());
        }
        let gate = self.wardrobe_lock();
        if revision.is_some_and(|v| v != self.wardrobe_revision()) {
            return Err(STALE.into());
        }
        let mut w = self.wardrobe(expected)?;
        let builds = profiles::state(&self.data)?;
        let active = builds.active;
        let available = builds.profiles.iter().any(|p| {
            p.id == active
                && (projection::allowed(p)
                    || (p.loader == "vanilla" && render::supports_vanilla(&p.version)))
        });
        let root = self.data.join("instances").join(&active);
        let mut warning = None;
        let refresh = matches!(
            action,
            Prepared::Skin(_, _, _, _, true)
                | Prepared::Cape(..)
                | Prepared::Other(
                    Op::DefaultModel { .. }
                    | Op::WearModel { .. }
                    | Op::ResetAppearance { .. }
                    | Op::Unlist { .. }
                    | Op::Edit { .. }
                    | Op::Select { .. }
                    | Op::Delete { .. }
                )
        );
        let action_kind = matches!(&action, Prepared::Skin(..) | Prepared::Other(Op::Keep { .. }));
        match action {
            Prepared::Cancelled(_) | Prepared::Other(Op::Status {}) => {}
            Prepared::Skin(_, name, model, image, wear) => w.import(&name, &image, model, wear)?,
            Prepared::Cape(_, image) => warning = w.replace_cape(image.as_ref())?,
            Prepared::Other(Op::ResetAppearance { .. }) => warning = w.reset_appearance()?,
            Prepared::Other(Op::DefaultModel { model, .. }) => w.set_default_model(model)?,
            Prepared::Other(Op::WearModel { id, model, .. }) => w.wear_model(&id, model)?,
            Prepared::Other(Op::Keep { id, name, .. }) => w.keep(&id, &name)?,
            Prepared::Other(Op::Unlist { id, .. }) => warning = w.unlist(&id)?,
            Prepared::Other(Op::Edit {
                name, id, model, ..
            }) => w.edit(&id, &name, model)?,
            Prepared::Other(Op::Select { id, .. }) => w.select(id)?,
            Prepared::Other(Op::Delete { id, .. }) => warning = w.delete(&id)?,
            Prepared::Other(Op::Export { id, .. }) => {
                let bytes = w.export_texture(&id)?;
                drop(gate);
                drop(job);
                return io::save(&self.data, &bytes);
            }
            Prepared::Other(Op::Render {
                instance, enable, ..
            }) => {
                if job.running && job.id == instance {
                    return Err(BUSY.into());
                }
                if job.uses(&instance) || self.bridge().using_profile(&instance) {
                    return Err("Закрой игру и лобби перед изменением режима показа.".into());
                }
                if instance.is_empty() || active != instance {
                    return Err("Сборка изменилась. Открой раздел заново.".into());
                }
                let p = profiles::get(&self.data, &instance)?;
                if enable && (w.key.name.is_empty() || !projection::allowed(&p)) {
                    return Err(UNAVAILABLE.into());
                }
                render::configure(&root, enable)?;
            }
            _ => return Err(STALE.into()),
        }
        if refresh || action_kind {
            self.outfit_revision.fetch_add(1, std::sync::atomic::Ordering::Release);
        }
        let mut display_error = None;
        if refresh {
            let rooms = self.bridge().profiles();
            for id in &rooms {
                let mut b = self.bridge_for(id);
                if !b.using_profile(id) {
                    continue;
                }
                w.exchange_in_room();
                if b.update_skins(&w, w.sharing()).is_err() {
                    // A worker that cannot acknowledge revocation may not keep sending.
                    b.shutdown();
                    warning = Some(
                        "Настройки сохранены. Обмен не подтверждён, соединение со Steam закрыто.",
                    );
                }
            }
            for game in job.games().filter(|g| !rooms.contains(&g.id)) {
                if let Ok(p) = profiles::get(&self.data, &game.id) {
                    display_error = Projection::new(self, &p, &w).prepare().err();
                }
            }
        }
        let enabled = if active.is_empty() {
            false
        } else {
            render::status(&root).unwrap_or_else(|e| {
                display_error = Some(e);
                false
            })
        };
        if enabled
            && !job.running
            && !job.playing
            && !self.bridge().in_room()
            && render::update(&root, &[]).is_err()
        {
            display_error = Some(CLEANUP.into());
        }
        drop(job);
        if revision.is_some() { return Ok(Value::Null); }
        let mut state = w.view();
        state["wardrobeRevision"] = json!(self.wardrobe_revision());
        state["instance"] = json!(active);
        state["renderAvailable"] = json!(available);
        state["render"] = json!(enabled);
        state["renderError"] = json!(display_error);
        if warning.is_some() {
            state["error"] = json!(warning);
        }
        Ok(state)
    }
}
