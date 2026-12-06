# bitel — Pitch & Go-to-Market

**Satu kalimat:** Asisten AI buat developer Bittensor — bantu pilih subnet, tes inference, dan verifikasi output dengan yakin, bukan tebak-tebakan.

## Masalah (nyata, dirasakan developer)

Bittensor punya puluhan subnet inference, tapi developer yang mau pakai bingung:

1. **Subnet mana yang bagus?** Tidak ada cara cepat membandingkan kualitas output, latensi, dan harga antar subnet. Developer harus coba satu-satu secara manual.
2. **Output-nya bisa dipercaya?** Inference dari subnet desentralisasi tidak ada jaminan kualitas. Satu jawaban bagus belum tentu konsisten — developer tidak tahu seberapa bisa output itu diandalkan.
3. **TEE-nya beneran?** Beberapa subnet mengklaim jalan di Trusted Execution Environment (Intel TDX), tapi tidak ada cara mudah buat developer memverifikasi klaim itu sendiri.
4. **Dokumentasi tersebar.** Informasi subnet, harga, dan cara pakai tersebar di banyak tempat — developer baru butuh waktu lama buat onboarding.

Akibatnya: developer buang waktu berjam-jam buat riset manual, salah pilih subnet, atau ragu pakai inference desentralisasi sama sekali.

## Target pengguna

1. **Developer aplikasi** yang membangun di atas subnet inference Bittensor (butuh pilih subnet + tes output).
2. **Tim subnet** yang mau memvalidasi kualitas subnet mereka sendiri sebelum promosi.
3. **Validator / miner** yang mengevaluasi kualitas subnet.
4. **Developer baru** yang onboarding ke ekosistem Bittensor dan butuh panduan cepat.

## Solusi: bitel

Asisten AI (chat + web) dengan 7 tool khusus Bittensor:

- **cek_subnet** — info subnet live dari chain (neuron, harga, stake, emisi).
- **test_inference** — tes inference ke subnet, plus mode banding: satu prompt ke beberapa endpoint sekaligus, lalu bandingkan jawaban, latensi, dan biaya.
- **verifikasi_output** — verifikasi kualitas output secara statistik (sampling + batas error Clopper-Pearson + tamper check), jadi developer tahu seberapa bisa output diandalkan — bukan dari satu jawaban saja.
- **cek_atestasi** — verifikasi quote TDX (Intel DCAP) sampai ke root CA, jadi klaim TEE bisa dicek, bukan sekadar dipercaya.
- **ambil_docs** — ambil + ringkas dokumentasi Bittensor (semantic search, multi-sumber).
- **edit_file + run_command** — bantu developer mengubah kode dan mendiagnosis error saat integrasi.

Backend inference memakai subnet Bittensor sendiri (SayGM, subnet 28) — bitel makan dog food-nya sendiri.

## Kenapa sekarang & kenapa menang

- Ekosistem Bittensor terus tumbuh (puluhan subnet aktif), tapi tooling developer masih minim — celahnya nyata dan belum diisi.
- Pembeda bitel bukan sekadar "chatbot Bittensor": **verifikasi output statistik + verifikasi atestasi TDX** adalah kemampuan yang tidak dimiliki tool lain. Developer tidak cuma dapat jawaban, tapi dapat **keyakinan**.
- Dibangun di atas pola yang terbukti (agent loop + tool + transport OpenAI-compatible), dites 55/55 lolos, dan backend-nya bisa diganti ke provider inference Bittensor mana pun tanpa ubah kode.

## Go-to-market

1. **Open-source, gratis dipakai.** Repo publik di GitHub (SlametKoplingg/bitel) dengan setup jelas — developer bisa jalanin sendiri dalam hitungan menit.
2. **Masuk ke komunitas developer Bittensor.** Demo di Discord / X Bittensor, dokumentasi yang menjawab pertanyaan paling umum ("subnet mana buat X?", "output ini bisa dipercaya?").
3. **Jadi rujukan di dokumentasi.** Target: bitel disebut sebagai tool bantu saat developer memilih dan mengetes subnet inference.
4. **Iterasi dari feedback developer.** Fitur berikutnya diprioritaskan dari masalah nyata yang dilaporkan pengguna (mis. subnet yang paling sering dibandingkan, jenis verifikasi yang paling dibutuhkan).

## Keberlanjutan (sustainability)

- **Biaya operasional rendah:** backend inference memakai subnet Bittensor (bayar per token, tanpa server mahal); versi self-host gratis.
- **Model terbuka:** inti tetap open-source. Ke depan, versi hosted (tanpa setup) bisa jadi opsi berbayar ringan buat tim yang tidak mau self-host — inti gratisnya tetap jalan.
- **Dipelihara komunitas:** tool yang dipakai developer cenderung dikontribusi balik (subnet baru, perbaikan docs, template verifikasi).

## Ringkasan buat juri

| Kriteria (Track 3) | Bukti di bitel |
|---|---|
| Kualitas produk & UX (30%) | Web UI baru (gelap, GSAP, logo), chat + tool terpadu, dites lokal 4 endpoint lolos |
| Kedalaman integrasi (25%) | cek_subnet live dari chain, test_inference + banding multi-subnet, backend SayGM (SN28) |
| Potensi pasar (20%) | Masalah nyata developer, target pengguna jelas, go-to-market + keberlanjutan di atas |
| Inovasi (15%) | Verifikasi output statistik + verifikasi atestasi TDX — pembeda yang tidak dimiliki tool lain |
| Eksekusi teknis (10%) | 55 tes, 0 gagal; arsitektur rapi; error handling + retry |

**Status:** prototipe jalan (lokal), repo publik, deploy live + video demo menyusul sebelum deadline 12 Jan 2027.
