//! Capas: buscadas pela rede quando há internet, mantidas apenas em memória (nada vai para o disco).
//! Enquanto não chega, a capa fica como um bloco neutro.
//!
//! A fila fica na thread da interface e é atendida do pedido mais novo para o mais antigo: quem acabou de
//! aparecer na tela passa na frente, e o que já saiu (linha reciclada) é descartado sem ir à rede.
//! Falha de rede não é definitiva: o pedido volta para a fila e é refeito enquanto houver um widget esperando.

use gtk4 as gtk;
use gtk::{gdk, gdk_pixbuf, gio, glib, prelude::*};
use std::{
    cell::RefCell,
    collections::{HashMap, HashSet},
    rc::Rc,
    sync::{Arc, Mutex, mpsc},
    time::Duration,
};

const MAX_CACHED: usize = 300; // ~15 KB cada (JPEG de 160 px), limite de ~4,5 MB
const WORKERS: usize = 6;
const RETRY_SECS: [u32; 5] = [2, 5, 15, 30, 60]; // espera crescente; depois fica na última

#[derive(Debug, PartialEq)]
pub enum Fail {
    Temporary, // sem rede, timeout, 429 ou erro do servidor: vale tentar de novo
    Missing,   // a imagem não existe nesse endereço
}

struct Pending {
    urls: Vec<String>, // a primeira é a da vez; as outras são reservas se ela não existir
    waiting: Vec<(glib::WeakRef<gtk::Picture>, i32)>,
    tries: usize,
}

#[derive(Default)]
struct State {
    tx: Option<mpsc::Sender<(String, String)>>,
    bytes: HashMap<String, Rc<Vec<u8>>>,
    pending: HashMap<String, Pending>,
    queue: Vec<String>, // pilha: o topo é o pedido mais recente
    inflight: HashSet<String>,
    missing: HashSet<String>,
}

thread_local! { static ST: RefCell<State> = RefCell::new(State::default()); }

/// Pede a imagem em `size` px quando for capa quadrada do YT Music.
fn sized_url(u: &str, size: u32) -> String {
    if u.contains("googleusercontent.com") {
        if let Some(i) = u.rfind("=w") {
            return format!("{}=w{size}-h{size}-l90-rj", &u[..i]);
        }
    }
    u.to_string()
}

/// Endereços a tentar, em ordem: o salvo (no tamanho pedido) e a miniatura do vídeo.
fn candidates(id: &str, thumb: &Option<String>, size: u32) -> Vec<String> {
    let mut urls: Vec<String> = thumb.iter().map(|u| sized_url(u, size)).collect();
    let video = format!("https://i.ytimg.com/vi/{id}/mqdefault.jpg");
    if !id.is_empty() && !urls.contains(&video) {
        urls.push(video);
    }
    urls
}

/// Recorta o centro (capas de vídeo são 16:9) e escala para `px`.
fn texture(bytes: &[u8], px: i32) -> Option<gdk::Texture> {
    let stream = gio::MemoryInputStream::from_bytes(&glib::Bytes::from(bytes));
    let pb = gdk_pixbuf::Pixbuf::from_stream(&stream, gio::Cancellable::NONE).ok()?;
    let (w, h) = (pb.width(), pb.height());
    let side = w.min(h);
    let square = pb.new_subpixbuf((w - side) / 2, (h - side) / 2, side, side);
    let scaled = square.scale_simple(px, px, gdk_pixbuf::InterpType::Bilinear)?;
    Some(gdk::Texture::for_pixbuf(&scaled))
}

/// Inicia as threads de download. `emit` entrega (chave, bytes ou o tipo de falha).
pub fn init(emit: impl Fn(String, Result<Vec<u8>, Fail>) + Send + Sync + 'static) {
    let (tx, rx) = mpsc::channel::<(String, String)>();
    ST.with(|s| s.borrow_mut().tx = Some(tx));
    let rx = Arc::new(Mutex::new(rx));
    let emit = Arc::new(emit);
    let agent: ureq::Agent =
        ureq::Agent::config_builder().timeout_global(Some(Duration::from_secs(10))).build().into();
    let debug = std::env::var_os("TOCA_DEBUG").is_some();
    for _ in 0..WORKERS {
        let (rx, emit, agent) = (rx.clone(), emit.clone(), agent.clone());
        std::thread::spawn(move || {
            loop {
                let next = rx.lock().map(|r| r.recv());
                let Ok(Ok((key, url))) = next else { break };
                let res = agent.get(&url).call().and_then(|mut r| r.body_mut().read_to_vec()).map_err(|e| {
                    if debug {
                        eprintln!("[capa] {key}: {e}");
                    }
                    match e {
                        ureq::Error::StatusCode(c) if (400..500).contains(&c) && c != 408 && c != 429 => Fail::Missing,
                        _ => Fail::Temporary,
                    }
                });
                emit(key, res);
            }
        });
    }
    // a rede voltou: não espera o próximo intervalo
    gio::NetworkMonitor::default().connect_network_changed(|_, available| {
        if available {
            retry_all();
        }
    });
}

/// Mostra a capa em `pic` (pede à rede se ainda não estiver em memória).
pub fn apply(pic: &gtk::Picture, id: &str, thumb: &Option<String>, px: i32) {
    apply_key(pic, id, id, thumb, px, 160);
}

/// Capa grande (página "Agora tocando"): só uma fica em memória por vez.
pub fn apply_big(pic: &gtk::Picture, id: &str, thumb: &Option<String>, px: i32) {
    apply_key(pic, &format!("{id}@big"), id, thumb, px, 544);
}

fn apply_key(pic: &gtk::Picture, key: &str, id: &str, thumb: &Option<String>, px: i32, size: u32) {
    pic.set_widget_name(key); // linhas são recicladas: o nome diz a qual imagem o widget pertence
    pic.set_paintable(gdk::Paintable::NONE);
    let cached = ST.with(|s| s.borrow().bytes.get(key).cloned());
    if let Some(b) = cached {
        if let Some(t) = texture(&b, px) {
            pic.set_paintable(Some(&t));
        }
        return;
    }
    ST.with(|s| {
        let mut s = s.borrow_mut();
        if s.missing.contains(key) {
            return;
        }
        let urls = candidates(id, thumb, size);
        if urls.is_empty() {
            return;
        }
        let p = s.pending.entry(key.to_string()).or_insert_with(|| Pending { urls, waiting: vec![], tries: 0 });
        p.waiting.push((pic.downgrade(), px));
        // vai (ou volta) para o topo; se está esperando um novo intervalo, entra agora
        if !s.inflight.contains(key) {
            s.queue.retain(|k| k != key);
            s.queue.push(key.to_string());
        }
    });
    pump();
}

/// Tira da lista quem já foi destruído ou reciclado para outra imagem.
fn drop_gone(key: &str, p: &mut Pending) {
    p.waiting.retain(|(w, _)| w.upgrade().is_some_and(|pic| pic.widget_name() == key));
}

/// Ocupa as threads livres com os pedidos mais recentes que ainda interessam.
fn pump() {
    ST.with(|s| {
        let s = &mut *s.borrow_mut();
        while s.inflight.len() < WORKERS {
            let Some(key) = s.queue.pop() else { break };
            let Some(p) = s.pending.get_mut(&key) else { continue };
            drop_gone(&key, p);
            let Some(url) = p.urls.first().cloned().filter(|_| !p.waiting.is_empty()) else {
                s.pending.remove(&key);
                continue;
            };
            if let Some(tx) = &s.tx {
                if tx.send((key.clone(), url)).is_ok() {
                    s.inflight.insert(key);
                }
            }
        }
    });
}

/// Recoloca na fila tudo o que está esperando um novo intervalo.
fn retry_all() {
    ST.with(|s| {
        let s = &mut *s.borrow_mut();
        for (key, p) in s.pending.iter_mut() {
            p.tries = 0;
            if !s.inflight.contains(key) && !s.queue.contains(key) {
                s.queue.push(key.clone());
            }
        }
    });
    pump();
}

pub fn deliver(key: String, res: Result<Vec<u8>, Fail>) {
    let mut show = None;
    let mut wait = None;
    ST.with(|s| {
        let s = &mut *s.borrow_mut();
        s.inflight.remove(&key);
        let Some(mut p) = s.pending.remove(&key) else { return };
        match res {
            Ok(bytes) => {
                if s.bytes.len() >= MAX_CACHED {
                    s.bytes.clear();
                }
                if key.ends_with("@big") {
                    s.bytes.retain(|k, _| !k.ends_with("@big")); // só a capa grande atual fica
                }
                drop_gone(&key, &mut p);
                let bytes = Rc::new(bytes);
                s.bytes.insert(key.clone(), bytes.clone());
                show = Some((bytes, p.waiting));
            }
            Err(Fail::Missing) => {
                p.urls.remove(0);
                if p.urls.is_empty() {
                    s.missing.insert(key.clone());
                } else {
                    s.queue.push(key.clone());
                    s.pending.insert(key.clone(), p);
                }
            }
            Err(Fail::Temporary) => {
                drop_gone(&key, &mut p);
                if !p.waiting.is_empty() {
                    wait = Some(RETRY_SECS[p.tries.min(RETRY_SECS.len() - 1)]);
                    p.tries += 1;
                    s.pending.insert(key.clone(), p);
                }
            }
        }
    });
    if let Some((bytes, waiting)) = show {
        for (w, px) in waiting {
            if let (Some(pic), Some(t)) = (w.upgrade(), texture(&bytes, px)) {
                pic.set_paintable(Some(&t));
            }
        }
    }
    if let Some(secs) = wait {
        glib::timeout_add_seconds_local_once(secs, move || {
            ST.with(|s| {
                let s = &mut *s.borrow_mut();
                if s.pending.contains_key(&key) && !s.inflight.contains(&key) && !s.queue.contains(&key) {
                    s.queue.insert(0, key); // repetição não passa na frente de quem acabou de aparecer
                }
            });
            pump();
        });
    }
    pump();
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn enderecos_tem_reserva() {
        let saved = Some("https://yt3.googleusercontent.com/abc=w120-h120-l90-rj".to_string());
        assert_eq!(
            candidates("vid", &saved, 160),
            ["https://yt3.googleusercontent.com/abc=w160-h160-l90-rj", "https://i.ytimg.com/vi/vid/mqdefault.jpg"]
        );
        assert_eq!(candidates("vid", &None, 160), ["https://i.ytimg.com/vi/vid/mqdefault.jpg"]);
    }
}
