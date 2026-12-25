use std::collections::HashSet;
use std::path::Path;
use std::time::Instant;

use awpy::geometry::VisibilityMesh;
use awpy::map_control::{
    Observer, Occluder, Params, Team, raycast_control, reachability_control, vision_control,
};
use awpy::nav::{Nav, PathWeight};
use awpy::Parser;

fn time_ms<T>(label: &str, f: impl FnOnce() -> T) -> (T, f64) {
    let t0 = Instant::now();
    let res = f();
    let ms = t0.elapsed().as_secs_f64() * 1000.0;
    println!("{label:<28} {ms:9.2} ms");
    (res, ms)
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args.len() < 5 {
        eprintln!("Usage: awpy-oracle <bench|dump> <dem> <nav> <mesh> [out_dir]");
        std::process::exit(1);
    }
    let mode = &args[1];
    let dem_path = Path::new(&args[2]);
    let nav_path = Path::new(&args[3]);
    let mesh_path = Path::new(&args[4]);

    if mode == "bench" {
        println!("=== Rust awpy 3.7.0 Baseline ({}) ===", dem_path.file_name().and_then(|s| s.to_str()).unwrap_or("demo"));
        let p = Parser::from_file(dem_path).unwrap();
        let (hdr, _) = time_ms("file_header", || p.file_header().unwrap());
        let (info, _) = time_ms("file_info", || p.file_info().unwrap());
        println!(
            "  map={:?} tickrate={:.2} ticks={:?}",
            hdr.map_name,
            p.tickrate(),
            info.playback_ticks
        );

        let p = Parser::from_file(dem_path).unwrap();
        let (msgs, _) = time_ms("messages", || p.messages().unwrap());
        let p = Parser::from_file(dem_path).unwrap();
        let (evts, _) = time_ms("events(None)", || p.events(None).unwrap());
        let p = Parser::from_file(dem_path).unwrap();
        let (rounds, _) = time_ms("rounds", || p.rounds().unwrap());
        let p = Parser::from_file(dem_path).unwrap();
        let (players, _) = time_ms("players", || p.players().unwrap());
        let p = Parser::from_file(dem_path).unwrap();
        let (kills, _) = time_ms("kills", || p.kills().unwrap());
        let p = Parser::from_file(dem_path).unwrap();
        let (ed, _) = time_ms("event_datasets(ALL)", || p.event_datasets().unwrap());
        let p = Parser::from_file(dem_path).unwrap();
        let (proj, _) = time_ms("projectiles(ALL)", || p.projectiles().unwrap());
        let p = Parser::from_file(dem_path).unwrap();
        let (items, _) = time_ms("item_events", || p.item_events().unwrap());
        let p = Parser::from_file(dem_path).unwrap();
        let (stats, _) = time_ms("player_stats", || p.player_stats(true).unwrap());
        let p = Parser::from_file(dem_path).unwrap();
        let (econ, _) = time_ms("round_economy", || p.round_economy().unwrap());
        let p = Parser::from_file(dem_path).unwrap();
        let (chat, _) = time_ms("chat", || p.chat().unwrap());
        let p = Parser::from_file(dem_path).unwrap();
        let (snaps, _) = time_ms("snapshots_every_64", || {
            p.snapshots_query(Some(64), &HashSet::new(), 0, i32::MAX)
                .unwrap()
        });

        let p = Parser::from_file(dem_path).unwrap();
        let (_, full_ms) = time_ms("FULL_MATCH_ALL", || {
            let r = p.rounds().unwrap();
            let pl = p.players().unwrap();
            let ed = p.event_datasets().unwrap();
            let pr = p.projectiles().unwrap();
            let it = p.item_events().unwrap();
            let ch = p.chat().unwrap();
            let ec = p.round_economy().unwrap();
            let st = p.player_stats_from(&ed, &r, true);
            let sn = p
                .snapshots_query(Some(64), &HashSet::new(), 0, i32::MAX)
                .unwrap();
            (r.len(), pl.len(), ed.kills.len(), pr.grenades.len(), it.len(), ch.len(), ec.len(), st.len(), sn.len())
        });

        println!(
            "  counts: msgs={} evts={} rounds={} players={} kills={} damages={} bomb={} blinds={} shots={} grenades={} fires={} smokes={} items={} chat={} econ={} stats={} snaps64={} full_ms={:.1}",
            msgs.len(),
            evts.len(),
            rounds.len(),
            players.len(),
            kills.len(),
            ed.damages.len(),
            ed.bomb.len(),
            ed.blinds.len(),
            ed.shots.len(),
            proj.grenades.len(),
            proj.fires.len(),
            proj.smokes.len(),
            items.len(),
            chat.len(),
            econ.len(),
            stats.len(),
            snaps.len(),
            full_ms
        );

        let (nav, _) = time_ms("nav_from_file", || Nav::from_file(nav_path).unwrap());
        let (vis, _) = time_ms("vis_from_file", || {
            VisibilityMesh::from_file(mesh_path).unwrap()
        });
        println!(
            "  nav: areas={} v={} | mesh: tris={}",
            nav.area_count(),
            nav.version,
            vis.triangle_count()
        );

        let mut by_tick: Vec<(i32, Vec<Observer>)> = Vec::new();
        for s in &snaps {
            if s.health <= 0 {
                continue;
            }
            let team = match s.side {
                Some("counter-terrorist") => Team::Ct,
                Some("terrorist") => Team::T,
                _ => continue,
            };
            let (Some(x), Some(y), Some(z)) = (s.x, s.y, s.z) else {
                continue;
            };
            let obs = Observer {
                pos: [x, y, z],
                team,
                crouched: s.is_crouched,
                blind: s.is_blinded,
                yaw: Some(s.yaw),
            };
            if by_tick.last().is_some_and(|(t, _)| *t == s.tick) {
                by_tick.last_mut().unwrap().1.push(obs);
            } else {
                by_tick.push((s.tick, vec![obs]));
            }
        }
        let sample_ticks: Vec<&Vec<Observer>> = by_tick
            .iter()
            .filter(|(_, o)| o.len() >= 8)
            .take(100)
            .map(|(_, o)| o)
            .collect();

        let pts: Vec<[f32; 3]> = snaps
            .iter()
            .filter_map(|s| Some([s.x?, s.y?, s.z?]))
            .collect();
        let (found_cnt, _) = time_ms("nav_find_area_all_snaps", || {
            let mut c = 0usize;
            for &pt in &pts {
                if nav.find_area(pt).is_some() {
                    c += 1;
                }
            }
            c
        });

        let area_ids: Vec<u32> = nav.areas.iter().map(|a| a.area_id).collect();
        let n_areas = area_ids.len();
        let (path_sum, _) = time_ms("nav_find_path_500", || {
            let mut s = 0usize;
            for i in 0..500 {
                let a = area_ids[(i * 37) % n_areas];
                let b = area_ids[(i * 113 + 17) % n_areas];
                s += nav.find_path(a, b, PathWeight::Distance).len();
            }
            s
        });

        let mut ra = Vec::with_capacity(100_000);
        let mut rb = Vec::with_capacity(100_000);
        for i in 0..100_000usize {
            let a = nav.areas[(i * 13) % n_areas].centroid();
            let b = nav.areas[(i * 71 + 5) % n_areas].centroid();
            ra.push([a[0], a[1], a[2] + 64.0]);
            rb.push([b[0], b[1], b[2] + 46.0]);
        }
        let mut occ = vec![false; 100_000];
        let (occ_cnt, _) = time_ms("vis_occluded_100k", || {
            vis.occluded_into(&ra, &rb, &mut occ);
            occ.iter().filter(|&&b| b).count()
        });

        let params = Params::default();
        let smoke = [Occluder {
            center: [-1000.0, -500.0, -100.0],
            radius: 144.0,
        }];
        let (rc_sum, _) = time_ms("map_control_raycast_100t", || {
            let mut s = 0.0f64;
            for obs in &sample_ticks {
                s += raycast_control(&nav, &vis, obs, &smoke, &params).net_control as f64;
            }
            s
        });
        let (vc_sum, _) = time_ms("map_control_vision_100t", || {
            let mut s = 0.0f64;
            for obs in &sample_ticks {
                s += vision_control(&nav, &vis, obs, &smoke, &params).net_control as f64;
            }
            s
        });
        let (rch_sum, _) = time_ms("map_control_reach_100t", || {
            let mut s = 0.0f64;
            for obs in &sample_ticks {
                s += reachability_control(&nav, obs, &[], &params).net_control as f64;
            }
            s
        });
        println!(
            "  spatial checks: found={}/{} path_sum={} occ={}/100000 rc={:.4} vc={:.4} rch={:.4}",
            found_cnt,
            pts.len(),
            path_sum,
            occ_cnt,
            rc_sum,
            vc_sum,
            rch_sum
        );
    } else if mode == "dump" {
        let out_dir = Path::new(args.get(5).expect("out_dir required"));
        std::fs::create_dir_all(out_dir).unwrap();
        let p = Parser::from_file(dem_path).unwrap();
        let rounds = p.rounds().unwrap();
        let players = p.players().unwrap();
        let ed = p.event_datasets().unwrap();
        let proj = p.projectiles().unwrap();
        let items = p.item_events().unwrap();
        let chat = p.chat().unwrap();
        let econ = p.round_economy().unwrap();
        let stats = p.player_stats_from(&ed, &rounds, true);
        let snaps = p
            .snapshots_query(Some(64), &HashSet::new(), 0, i32::MAX)
            .unwrap();
        fn write_json<T: serde::Serialize>(out_dir: &Path, name: &str, val: &T) {
            std::fs::write(out_dir.join(name), serde_json::to_vec(val).unwrap()).unwrap();
        }
        write_json(out_dir, "rounds.json", &rounds);
        write_json(out_dir, "players.json", &players);
        write_json(out_dir, "kills.json", &ed.kills);
        write_json(out_dir, "damages.json", &ed.damages);
        write_json(out_dir, "bomb.json", &ed.bomb);
        write_json(out_dir, "blinds.json", &ed.blinds);
        write_json(out_dir, "shots.json", &ed.shots);
        write_json(out_dir, "grenades.json", &proj.grenades);
        write_json(out_dir, "fires.json", &proj.fires);
        write_json(out_dir, "smokes.json", &proj.smokes);
        write_json(out_dir, "item_events.json", &items);
        write_json(out_dir, "chat.json", &chat);
        write_json(out_dir, "round_economy.json", &econ);
        write_json(out_dir, "player_stats.json", &stats);
        write_json(out_dir, "snapshots_64.json", &snaps);
        println!("Dumped oracle datasets to {}", out_dir.display());
    }
}
