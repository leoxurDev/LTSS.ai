"""Multi-language catalog, UI localization dictionary, WebVTT subtitles & DB-cached AI translation service."""

import hashlib
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional

from app.config import get_setting

TRANSLATION_FAST_MODEL = "gemini-flash-lite-latest"

SUPPORTED_LANGUAGES: List[Dict[str, Any]] = [
    {"code": "en", "english_name": "English", "native_name": "English", "bcp47": "en-US", "rtl": False},
    {"code": "ta", "english_name": "Tamil", "native_name": "தமிழ்", "bcp47": "ta-IN", "rtl": False},
    {"code": "hi", "english_name": "Hindi", "native_name": "हिन्दी", "bcp47": "hi-IN", "rtl": False},
    {"code": "te", "english_name": "Telugu", "native_name": "తెలుగు", "bcp47": "te-IN", "rtl": False},
    {"code": "kn", "english_name": "Kannada", "native_name": "ಕನ್ನಡ", "bcp47": "kn-IN", "rtl": False},
    {"code": "ml", "english_name": "Malayalam", "native_name": "മലയാളം", "bcp47": "ml-IN", "rtl": False},
    {"code": "mr", "english_name": "Marathi", "native_name": "मराठी", "bcp47": "mr-IN", "rtl": False},
    {"code": "bn", "english_name": "Bengali", "native_name": "বাংলা", "bcp47": "bn-IN", "rtl": False},
    {"code": "gu", "english_name": "Gujarati", "native_name": "ગુજરાતી", "bcp47": "gu-IN", "rtl": False},
    {"code": "pa", "english_name": "Punjabi", "native_name": "ਪੰਜਾਬੀ", "bcp47": "pa-IN", "rtl": False},
    {"code": "or", "english_name": "Odia", "native_name": "ଓଡ଼ିଆ", "bcp47": "or-IN", "rtl": False},
    {"code": "ur", "english_name": "Urdu", "native_name": "اردو", "bcp47": "ur-IN", "rtl": True},
    {"code": "es", "english_name": "Spanish", "native_name": "Español", "bcp47": "es-ES", "rtl": False},
    {"code": "fr", "english_name": "French", "native_name": "Français", "bcp47": "fr-FR", "rtl": False},
    {"code": "de", "english_name": "German", "native_name": "Deutsch", "bcp47": "de-DE", "rtl": False},
    {"code": "pt", "english_name": "Portuguese", "native_name": "Português", "bcp47": "pt-BR", "rtl": False},
    {"code": "ja", "english_name": "Japanese", "native_name": "日本語", "bcp47": "ja-JP", "rtl": False},
    {"code": "zh-CN", "english_name": "Chinese (Simplified)", "native_name": "简体中文", "bcp47": "zh-CN", "rtl": False},
    {"code": "ko", "english_name": "Korean", "native_name": "한국어", "bcp47": "ko-KR", "rtl": False},
    {"code": "ar", "english_name": "Arabic", "native_name": "العربية", "bcp47": "ar-SA", "rtl": True},
    {"code": "it", "english_name": "Italian", "native_name": "Italiano", "bcp47": "it-IT", "rtl": False},
    {"code": "nl", "english_name": "Dutch", "native_name": "Nederlands", "bcp47": "nl-NL", "rtl": False},
]

LANGUAGE_MAP: Dict[str, Dict[str, Any]] = {lang["code"]: lang for lang in SUPPORTED_LANGUAGES}

_UI_BASE_EN: Dict[str, str] = {
    "nav_workspaces": "Workspaces",
    "nav_courses": "Courses",
    "nav_my_courses": "My Courses",
    "nav_tracking": "Mandatory Tracking",
    "nav_settings": "Settings & Roles",
    "nav_preferences": "Language & Profile",
    "nav_admin": "Django Admin",
    "academy_badge": "Learning Academy",
    "courses_hero_badge": "LTSS Learning Academy",
    "courses_hero_title": "Structured Technical Courses",
    "courses_hero_sub": "Interactive video lessons & bite clips, visual galleries, executive audio overviews, flip flashcards, SOPs, TUD books, and 90% certification exams.",
    "search_placeholder": "Search courses by stack, domain, or title...",
    "all_domains": "All Domains",
    "all_statuses": "All Statuses",
    "status_mandatory": "Mandatory",
    "status_in_progress": "In Progress",
    "status_certified": "Certified",
    "search_btn": "Search",
    "open_course": "Open Course",
    "continue_course": "Continue Course",
    "certificate": "Certificate",
    "view_certificate": "View Certificate",
    "download_pdf_cert": "Download PDF Certificate",
    "certificate_title": "Certificate of Completion",
    "course_syllabus": "Course Syllabus",
    "video_lessons": "Video Lessons & SOPs",
    "tud_book": "Architecture Book (TUD)",
    "audio_briefing": "Audio Briefing",
    "flashcards": "Flashcards",
    "visual_gallery": "Visual Gallery",
    "cert_exam": "Certification Exam",
    "mark_complete_next": "Mark Step Complete & Next",
    "prev_step": "Previous Step",
    "next_step": "Next Step",
    "dub_audio_label": "Voice & Subtitles Language",
    "dub_enable": "Hear in Chosen Language",
    "dub_playing": "Language Dub Active (Original Muted)",
    "subtitles_hint": "Subtitles & Voice Dubbing active in:",
    "bit_clips_title": "Bite-Sized Micro-Clips (Bit Videos)",
    "bit_clips_hint": "Click any concept bite to jump video timeline",
    "preferences_title": "Language & User Preferences",
    "preferences_sub": "Choose your personal language for all transcripts, SOPs, TUD guides, assessments, course audio overviews, subtitles, and video dubbing.",
    "save_language": "Save Language Preference",
    "language_saved": "Your language preference has been updated across all workspaces, courses, and video players.",
    "platform_default_lang": "Platform Default Language",
    "take_assessment": "Take Assessment",
    "submit_assessment": "Submit Assessment Answers",
    "master_transcript": "Master Transcript",
    "technical_sop": "Technical SOP",
    "keyframes": "Keyframes",
    "translating_live": "Localizing content...",
}

UI_TRANSLATIONS: Dict[str, Dict[str, str]] = {
    "es": {
        "nav_workspaces": "Espacios",
        "nav_courses": "Cursos",
        "nav_my_courses": "Mis Cursos",
        "nav_tracking": "Seguimiento Obligatorio",
        "nav_settings": "Ajustes y Roles",
        "nav_preferences": "Idioma y Perfil",
        "academy_badge": "Academia de Aprendizaje",
        "courses_hero_title": "Cursos Técnicos Estructurados",
        "courses_hero_sub": "Lecciones en video, clips cortos, galerías visuales, resúmenes de audio, tarjetas interactivas, SOP, libros TUD y exámenes de certificación.",
        "search_placeholder": "Buscar cursos por tecnología, dominio o título...",
        "all_domains": "Todos los Dominios",
        "all_statuses": "Todos los Estados",
        "status_mandatory": "Obligatorio",
        "status_in_progress": "En Progreso",
        "status_certified": "Certificado",
        "search_btn": "Buscar",
        "open_course": "Abrir Curso",
        "certificate": "Certificado",
        "view_certificate": "Ver Certificado",
        "download_pdf_cert": "Descargar Certificado PDF",
        "certificate_title": "Certificado de Finalización",
        "course_syllabus": "Programa del Curso",
        "video_lessons": "Lecciones de Video y SOP",
        "tud_book": "Libro de Arquitectura (TUD)",
        "audio_briefing": "Resumen en Audio",
        "flashcards": "Tarjetas de Estudio",
        "visual_gallery": "Galería Visual",
        "cert_exam": "Examen de Certificación",
        "mark_complete_next": "Marcar Paso Completo y Siguiente",
        "prev_step": "Paso Anterior",
        "next_step": "Siguiente Paso",
        "dub_audio_label": "Idioma de Voz y Subtítulos",
        "dub_enable": "Escuchar en Idioma Elegido",
        "dub_playing": "Doblaje Activo (Audio Original Silenciado)",
        "subtitles_hint": "Subtítulos y doblaje activos en:",
        "bit_clips_title": "Micro-Clips por Concepto",
        "bit_clips_hint": "Haz clic en un tema para saltar en el video",
        "preferences_title": "Idioma y Preferencias de Usuario",
        "preferences_sub": "Elige tu idioma personal para transcripciones, SOP, guías TUD, evaluaciones, audio de cursos, subtítulos y doblaje de video.",
        "save_language": "Guardar Preferencia de Idioma",
        "language_saved": "Tu idioma se actualizó en todos los espacios, cursos y reproductores de video.",
        "platform_default_lang": "Idioma Predeterminado de la Plataforma",
        "submit_assessment": "Enviar Respuestas de Evaluación",
        "master_transcript": "Transcripción Maestra",
        "technical_sop": "SOP Técnico",
        "keyframes": "Capturas Clave",
    },
    "fr": {
        "nav_workspaces": "Espaces",
        "nav_courses": "Cours",
        "nav_my_courses": "Mes Cours",
        "nav_tracking": "Suivi Obligatoire",
        "nav_settings": "Paramètres & Rôles",
        "nav_preferences": "Langue & Profil",
        "academy_badge": "Académie d'Apprentissage",
        "courses_hero_title": "Cours Techniques Structurés",
        "courses_hero_sub": "Leçons vidéo, extraits ciblés, galeries visuelles, résumés audio, cartes mémoire, SOP, guides TUD et examens de certification.",
        "search_placeholder": "Rechercher des cours par pile, domaine ou titre...",
        "all_domains": "Tous les Domaines",
        "all_statuses": "Tous les Statuts",
        "status_mandatory": "Obligatoire",
        "status_in_progress": "En Cours",
        "status_certified": "Certifié",
        "search_btn": "Rechercher",
        "open_course": "Ouvrir le Cours",
        "certificate": "Certificat",
        "view_certificate": "Voir le Certificat",
        "download_pdf_cert": "Télécharger le Certificat PDF",
        "certificate_title": "Certificat de Réussite",
        "course_syllabus": "Programme du Cours",
        "video_lessons": "Vidéos & SOP",
        "tud_book": "Livre d'Architecture (TUD)",
        "audio_briefing": "Briefing Audio",
        "flashcards": "Cartes Mémoire",
        "visual_gallery": "Galerie Visuelle",
        "cert_exam": "Examen de Certification",
        "mark_complete_next": "Terminer et Continuer",
        "prev_step": "Étape Précédente",
        "next_step": "Étape Suivante",
        "dub_audio_label": "Langue Audio & Sous-titres",
        "dub_enable": "Écouter dans la Langue Choisie",
        "dub_playing": "Doublage Actif (Son Original Coupé)",
        "subtitles_hint": "Sous-titres et doublage actifs en :",
        "preferences_title": "Langue et Préférences Utilisateur",
        "preferences_sub": "Choisissez votre langue pour les transcriptions, SOP, guides TUD, évaluations, audio et doublage vidéo.",
        "save_language": "Enregistrer la Langue",
        "language_saved": "Votre langue préférée a été mise à jour sur toute la plateforme.",
        "platform_default_lang": "Langue par Défaut de la Plateforme",
        "submit_assessment": "Soumettre l'Évaluation",
        "master_transcript": "Transcription Complète",
        "technical_sop": "SOP Technique",
        "keyframes": "Captures Clés",
    },
    "de": {
        "nav_workspaces": "Arbeitsbereiche",
        "nav_courses": "Kurse",
        "nav_my_courses": "Meine Kurse",
        "nav_tracking": "Pflichtkurse",
        "nav_settings": "Einstellungen & Rollen",
        "nav_preferences": "Sprache & Profil",
        "academy_badge": "Lernakademie",
        "courses_hero_title": "Strukturierte Technische Kurse",
        "search_placeholder": "Kurse nach Stack, Bereich oder Titel suchen...",
        "all_domains": "Alle Bereiche",
        "all_statuses": "Alle Status",
        "search_btn": "Suchen",
        "open_course": "Kurs Öffnen",
        "certificate": "Zertifikat",
        "view_certificate": "Zertifikat Ansehen",
        "download_pdf_cert": "PDF-Zertifikat Herunterladen",
        "certificate_title": "Abschlusszertifikat",
        "course_syllabus": "Kurslehrplan",
        "video_lessons": "Video-Lektionen & SOPs",
        "tud_book": "Architektur-Buch (TUD)",
        "audio_briefing": "Audio-Briefing",
        "flashcards": "Lernkarten",
        "visual_gallery": "Bildergalerie",
        "cert_exam": "Zertifizierungsprüfung",
        "mark_complete_next": "Abschließen & Weiter",
        "dub_audio_label": "Sprache für Ton & Untertitel",
        "dub_enable": "In Gewählter Sprache Anhören",
        "dub_playing": "Synchronisation Aktiv",
        "preferences_title": "Sprache & Benutzereinstellungen",
        "save_language": "Sprache Speichern",
        "language_saved": "Ihre Spracheinstellung wurde gespeichert.",
        "platform_default_lang": "Standard-Sprache der Plattform",
    },
    "pt": {
        "nav_workspaces": "Espaços",
        "nav_courses": "Cursos",
        "nav_my_courses": "Meus Cursos",
        "nav_tracking": "Rastreamento Obrigatório",
        "nav_settings": "Configurações e Funções",
        "nav_preferences": "Idioma e Perfil",
        "academy_badge": "Academia de Aprendizagem",
        "courses_hero_title": "Cursos Técnicos Estruturados",
        "search_btn": "Pesquisar",
        "open_course": "Abrir Curso",
        "view_certificate": "Ver Certificado",
        "download_pdf_cert": "Baixar Certificado PDF",
        "certificate_title": "Certificado de Conclusão",
        "course_syllabus": "Conteúdo do Curso",
        "video_lessons": "Aulas em Vídeo e SOPs",
        "tud_book": "Livro de Arquitetura (TUD)",
        "audio_briefing": "Resumo em Áudio",
        "flashcards": "Flashcards",
        "visual_gallery": "Galeria Visual",
        "cert_exam": "Exame de Certificação",
        "dub_enable": "Ouvir no Idioma Escolhido",
        "preferences_title": "Idioma e Preferências do Usuário",
        "save_language": "Salvar Preferência de Idioma",
        "platform_default_lang": "Idioma Padrão da Plataforma",
    },
    "hi": {
        "nav_workspaces": "कार्यक्षेत्र",
        "nav_courses": "पाठ्यक्रम",
        "nav_my_courses": "मेरे पाठ्यक्रम",
        "nav_tracking": "अनिवार्य ट्रैकिंग",
        "nav_settings": "सेटिंग्स और भूमिकाएँ",
        "nav_preferences": "भाषा और प्रोफ़ाइल",
        "academy_badge": "लर्निंग अकादमी",
        "courses_hero_title": "संरचित तकनीकी पाठ्यक्रम",
        "search_placeholder": "कोर्स, तकनीक या विषय खोजें...",
        "all_domains": "सभी डोमेन",
        "all_statuses": "सभी स्थितियाँ",
        "search_btn": "खोजें",
        "open_course": "कोर्स खोलें",
        "certificate": "प्रमाणपत्र",
        "view_certificate": "प्रमाणपत्र देखें",
        "download_pdf_cert": "PDF प्रमाणपत्र डाउनलोड करें",
        "certificate_title": "पूर्णता प्रमाणपत्र",
        "course_syllabus": "कोर्स पाठ्यक्रम",
        "video_lessons": "वीडियो पाठ और SOP",
        "tud_book": "आर्किटेक्चर पुस्तक (TUD)",
        "audio_briefing": "ऑडियो सारांश",
        "flashcards": "फ्लैशकार्ड",
        "visual_gallery": "दृश्य गैलरी",
        "cert_exam": "प्रमाणन परीक्षा",
        "mark_complete_next": "पूर्ण चिह्नित करें और आगे बढ़ें",
        "dub_audio_label": "आवाज़ और सबटाइटल भाषा",
        "dub_enable": "चयनित भाषा में सुनें",
        "dub_playing": "चयनित भाषा ऑडियो चालू",
        "preferences_title": "भाषा और उपयोगकर्ता प्राथमिकताएँ",
        "save_language": "भाषा सहेजें",
        "language_saved": "आपकी भाषा प्राथमिकता सफलतापूर्वक अपडेट हो गई है।",
        "platform_default_lang": "प्लेटफ़ॉर्म डिफ़ॉल्ट भाषा",
    },
    "ta": {
        "nav_workspaces": "பணியிடங்கள்",
        "nav_courses": "பாடநெறிகள்",
        "nav_my_courses": "எனது பாடநெறிகள்",
        "nav_tracking": "கட்டாய கண்காணிப்பு",
        "nav_settings": "அமைப்புகள் & பங்குகள்",
        "nav_preferences": "மொழி & சுயவிவரம்",
        "academy_badge": "கற்றல் அகாடமி",
        "courses_hero_title": "கட்டமைக்கப்பட்ட தொழில்நுட்ப பாடநெறிகள்",
        "search_placeholder": "பாடநெறி, தொழில்நுட்பம் அல்லது தலைப்பைத் தேடுங்கள்...",
        "all_domains": "அனைத்து துறைகளும்",
        "all_statuses": "அனைத்து நிலைகளும்",
        "search_btn": "தேடு",
        "open_course": "பாடத்தைத் திற",
        "certificate": "சான்றிதழ்",
        "view_certificate": "சான்றிதழைக் காண்க",
        "download_pdf_cert": "PDF சான்றிதழைப் பதிவிறக்கவும்",
        "certificate_title": "நிறைவுச் சான்றிதழ்",
        "course_syllabus": "பாடத்திட்டம்",
        "video_lessons": "வீடியோ பாடங்கள் & SOP",
        "tud_book": "கட்டமைப்பு நூல் (TUD)",
        "audio_briefing": "ஆடியோ சுருக்கம்",
        "flashcards": "ஃபிளாஷ் கார்டுகள்",
        "visual_gallery": "காட்சித் தொகுப்பு",
        "cert_exam": "சான்றிதழ் தேர்வு",
        "mark_complete_next": "முடித்ததாகக் குறி & அடுத்து",
        "dub_audio_label": "குரல் & துணைத் தலைப்பு மொழி",
        "dub_enable": "தேர்ந்தெடுத்த மொழியில் கேட்கவும்",
        "dub_playing": "தேர்ந்தெடுத்த மொழி ஆடியோ இயக்கத்தில் உள்ளது",
        "preferences_title": "மொழி & பயனர் விருப்பங்கள்",
        "save_language": "மொழியைச் சேமி",
        "language_saved": "உங்கள் மொழி விருப்பம் புதுப்பிக்கப்பட்டது.",
        "platform_default_lang": "தளத்தின் இயல்புநிலை மொழி",
        "translating_live": "தமிழில் மொழிபெயர்க்கிறது...",
    },
    "te": {
        "nav_workspaces": "వర్క్‌స్పేస్‌లు",
        "nav_courses": "కోర్సులు",
        "nav_my_courses": "నా కోర్సులు",
        "nav_tracking": "తప్పనిసరి ట్రాకింగ్",
        "nav_settings": "సెట్టింగ్‌లు & పాత్రలు",
        "nav_preferences": "భాష & ప్రొఫైల్",
        "academy_badge": "లెర్నింగ్ అకాడమీ",
        "courses_hero_title": "నిర్మాణాత్మక సాంకేతిక కోర్సులు",
        "search_placeholder": "కోర్సు, టెక్నాలజీ లేదా శీర్షికను వెతకండి...",
        "search_btn": "వెతకండి",
        "open_course": "కోర్సు ప్రారంభించండి",
        "continue_course": "కొనసాగించండి",
        "certificate": "సర్టిఫికెట్",
        "view_certificate": "సర్టిఫికెట్ చూడండి",
        "download_pdf_cert": "PDF సర్టిఫికెట్ డౌన్‌లోడ్",
        "certificate_title": "పూర్తి చేసిన సర్టిఫికెట్",
        "course_syllabus": "కోర్సు సిలబస్",
        "video_lessons": "వీడియో పాఠాలు & SOP",
        "tud_book": "ఆర్కిటెక్చర్ బుక్ (TUD)",
        "audio_briefing": "ఆడియో సారాంశం",
        "flashcards": "ఫ్లాష్‌కార్డ్స్",
        "visual_gallery": "దృశ్య గ్యాలరీ",
        "cert_exam": "సర్టిఫికేషన్ పరీక్ష",
        "mark_complete_next": "పూర్తయినట్లు గుర్తించి తదుపరి",
        "dub_audio_label": "వాయిస్ & సబ్‌టైటిల్స్ భాష",
        "dub_enable": "ఎంచుకున్న భాషలో వినండి",
        "dub_playing": "ఎంచుకున్న భాష ఆడియో సక్రియం",
        "preferences_title": "భాష & వినియోగదారు ప్రాధాన్యతలు",
        "save_language": "భాషను సేవ్ చేయండి",
        "language_saved": "మీ భాష ప్రాధాన్యత నవీకరించబడింది.",
        "platform_default_lang": "ప్లాట్‌ఫారమ్ డిఫాల్ట్ భాష",
        "translating_live": "తెలుగులోకి అనువదిస్తోంది...",
    },
    "kn": {
        "nav_workspaces": "ಕಾರ್ಯಕ್ಷೇತ್ರಗಳು",
        "nav_courses": "ಕೋರ್ಸ್‌ಗಳು",
        "nav_my_courses": "ನನ್ನ ಕೋರ್ಸ್‌ಗಳು",
        "nav_tracking": "ಕಡ್ಡಾಯ ಟ್ರ್ಯಾಕಿಂಗ್",
        "nav_settings": "ಸೆಟ್ಟಿಂಗ್‌ಗಳು ಮತ್ತು ಪಾತ್ರಗಳು",
        "nav_preferences": "ಭಾಷೆ ಮತ್ತು ಪ್ರೊಫೈಲ್",
        "academy_badge": "ಕಲಿಕಾ ಅಕಾಡೆಮಿ",
        "courses_hero_title": "ರಚನಾತ್ಮಕ ತಾಂತ್ರಿಕ ಕೋರ್ಸ್‌ಗಳು",
        "search_btn": "ಹುಡುಕಿ",
        "open_course": "ಕೋರ್ಸ್ ತೆರೆಯಿರಿ",
        "continue_course": "ಮುಂದುವರಿಸಿ",
        "certificate": "ಪ್ರಮಾಣಪತ್ರ",
        "view_certificate": "ಪ್ರಮಾಣಪತ್ರ ವೀಕ್ಷಿಸಿ",
        "download_pdf_cert": "PDF ಪ್ರಮಾಣಪತ್ರ ಡೌನ್‌ಲೋಡ್",
        "certificate_title": "ಪೂರ್ಣಗೊಳಿಸುವಿಕೆ ಪ್ರಮಾಣಪತ್ರ",
        "video_lessons": "ವೀಡಿಯೊ ಪಾಠಗಳು ಮತ್ತು SOP",
        "tud_book": "ಆರ್ಕಿಟೆಕ್ಚರ್ ಪುಸ್ತಕ (TUD)",
        "audio_briefing": "ಆಡಿಯೋ ಸಾರಾಂಶ",
        "flashcards": "ಫ್ಲ್ಯಾಶ್‌ಕಾರ್ಡ್‌ಗಳು",
        "visual_gallery": "ದೃಶ್ಯ ಗ್ಯಾಲರಿ",
        "cert_exam": "ಪ್ರಮಾಣೀಕರಣ ಪರೀಕ್ಷೆ",
        "dub_enable": "ಆಯ್ದ ಭಾಷೆಯಲ್ಲಿ ಕೇಳಿ",
        "preferences_title": "ಭಾಷೆ ಮತ್ತು ಬಳಕೆದಾರ ಆದ್ಯತೆಗಳು",
        "save_language": "ಭಾಷೆ ಉಳಿಸಿ",
        "translating_live": "ಕನ್ನಡಕ್ಕೆ ಅನುವಾದಿಸುತ್ತಿದೆ...",
    },
    "ml": {
        "nav_workspaces": "വർക്ക്‌സ്‌പെയ്‌സുകൾ",
        "nav_courses": "കോഴ്‌സുകൾ",
        "nav_my_courses": "എന്റെ കോഴ്‌സുകൾ",
        "nav_tracking": "നിർബന്ധിത ട്രാക്കിംഗ്",
        "nav_settings": "ക്രമീകരണങ്ങൾ & റോളുകൾ",
        "nav_preferences": "ഭാഷയും പ്രൊഫൈലും",
        "academy_badge": "ലേണിംഗ് അക്കാദമി",
        "courses_hero_title": "ഘടനാപരമായ സാങ്കേതിക കോഴ്‌സുകൾ",
        "search_btn": "തിരയുക",
        "open_course": "കോഴ്‌സ് തുറക്കുക",
        "continue_course": "തുടരുക",
        "certificate": "സർട്ടിഫിക്കറ്റ്",
        "view_certificate": "സർട്ടിഫിക്കറ്റ് കാണുക",
        "download_pdf_cert": "PDF സർട്ടിഫിക്കറ്റ് ഡൗൺലോഡ്",
        "certificate_title": "പൂർത്തീകരണ സർട്ടിഫിക്കറ്റ്",
        "video_lessons": "വീഡിയോ പാഠങ്ങൾ & SOP",
        "tud_book": "ആർക്കിടെക്ചർ പുസ്തകം (TUD)",
        "audio_briefing": "ഓഡിയോ സംഗ്രഹം",
        "flashcards": "ഫ്ലാഷ്‌കാർഡുകൾ",
        "visual_gallery": "വിഷ്വൽ ഗാലറി",
        "cert_exam": "സർട്ടിഫിക്കേഷൻ പരീക്ഷ",
        "dub_enable": "തിരഞ്ഞെടുത്ത ഭാഷയിൽ കേൾക്കുക",
        "preferences_title": "ഭാഷയും മുൻഗണനകളും",
        "save_language": "ഭാഷ സംരക്ഷിക്കുക",
        "translating_live": "മലയാളത്തിലേക്ക് വിവർത്തനം ചെയ്യുന്നു...",
    },
    "mr": {
        "nav_workspaces": "कार्यक्षेत्रे",
        "nav_courses": "अभ्यासक्रम",
        "nav_my_courses": "माझे अभ्यासक्रम",
        "nav_preferences": "भाषा आणि प्रोफाइल",
        "academy_badge": "लर्निंग अकॅडमी",
        "courses_hero_title": "संरचित तांत्रिक अभ्यासक्रम",
        "open_course": "अभ्यासक्रम उघडा",
        "dub_enable": "निवडलेल्या भाषेत ऐका",
        "preferences_title": "भाषा आणि प्राधान्ये",
        "save_language": "भाषा जतन करा",
        "translating_live": "मराठीत भाषांतर होत आहे...",
    },
    "bn": {
        "nav_workspaces": "ওয়ার্কস্পেস",
        "nav_courses": "কোর্সসমূহ",
        "nav_my_courses": "আমার কোর্স",
        "nav_preferences": "ভাষা ও প্রোফাইল",
        "academy_badge": "লার্নিং একাডেমি",
        "courses_hero_title": "কাঠামোগত কারিগরি কোর্স",
        "open_course": "কোর্স খুলুন",
        "dub_enable": "নির্বাচিত ভাষায় শুনুন",
        "preferences_title": "ভাষা এবং পছন্দসমূহ",
        "save_language": "ভাষা সংরক্ষণ করুন",
        "translating_live": "বাংলায় অনুবাদ করা হচ্ছে...",
    },
    "gu": {
        "nav_workspaces": "કાર્યક્ષેત્રો",
        "nav_courses": "અભ્યાસક્રમો",
        "nav_my_courses": "મારા અભ્યાસક્રમો",
        "nav_preferences": "ભાષા અને પ્રોફાઇલ",
        "academy_badge": "લર્નિંગ એકેડેમી",
        "courses_hero_title": "માળખાકીય ટેકનિકલ અભ્યાસક્રમો",
        "open_course": "કોર્સ ખોલો",
        "dub_enable": "પસંદ કરેલી ભાષામાં સાંભળો",
        "preferences_title": "ભાષા અને પસંદગીઓ",
        "save_language": "ભાષા સાચવો",
        "translating_live": "ગુજરાતીમાં અનુવાદ થઈ રહ્યો છે...",
    },
    "pa": {
        "nav_workspaces": "ਵਰਕਸਪੇਸ",
        "nav_courses": "ਕੋਰਸ",
        "nav_my_courses": "ਮੇਰੇ ਕੋਰਸ",
        "nav_preferences": "ਭਾਸ਼ਾ ਅਤੇ ਪ੍ਰੋਫਾਈਲ",
        "academy_badge": "ਲਰਨਿੰਗ ਅਕੈਡਮੀ",
        "courses_hero_title": "ਢਾਂਚਾਗਤ ਤਕਨੀਕੀ ਕੋਰਸ",
        "open_course": "ਕੋਰਸ ਖੋਲ੍ਹੋ",
        "dub_enable": "ਚੁਣੀ ਭਾਸ਼ਾ ਵਿੱਚ ਸੁਣੋ",
        "preferences_title": "ਭਾਸ਼ਾ ਅਤੇ ਤਰਜੀਹਾਂ",
        "save_language": "ਭਾਸ਼ਾ ਸੰਭਾਲੋ",
        "translating_live": "ਪੰਜਾਬੀ ਵਿੱਚ ਅਨੁਵਾਦ ਹੋ ਰਿਹਾ ਹੈ...",
    },
    "or": {
        "nav_workspaces": "ୱାର୍କସ୍ପେସ୍",
        "nav_courses": "ପାଠ୍ୟକ୍ରମ",
        "nav_my_courses": "ମୋର ପାଠ୍ୟକ୍ରମ",
        "nav_preferences": "ଭାଷା ଏବଂ ପ୍ରୋଫାଇଲ୍",
        "academy_badge": "ଲର୍ନିଂ ଏକାଡେମୀ",
        "courses_hero_title": "ସଂଗଠିତ ବୈଷୟିକ ପାଠ୍ୟକ୍ରମ",
        "open_course": "ପାଠ୍ୟକ୍ରମ ଖୋଲନ୍ତୁ",
        "dub_enable": "ମନୋନୀତ ଭାଷାରେ ଶୁଣନ୍ତୁ",
        "preferences_title": "ଭାଷା ଏବଂ ପସନ୍ଦ",
        "save_language": "ଭାଷା ସଞ୍ଚୟ କରନ୍ତୁ",
        "translating_live": "ଓଡ଼ିଆରେ ଅନୁବାଦ ହେଉଛି...",
    },
    "ur": {
        "nav_workspaces": "ورک اسپیس",
        "nav_courses": "کورسز",
        "nav_my_courses": "میرے کورسز",
        "nav_preferences": "زبان اور پروفائل",
        "academy_badge": "لرننگ اکیڈمی",
        "courses_hero_title": "منظم تکنیکی کورسز",
        "open_course": "کورس کھولیں",
        "dub_enable": "منتخب زبان میں سنیں",
        "preferences_title": "زبان اور ترجیحات",
        "save_language": "زبان محفوظ کریں",
        "translating_live": "اردو میں ترجمہ ہو رہا ہے...",
    },
    "ja": {
        "nav_workspaces": "ワークスペース",
        "nav_courses": "コース一覧",
        "nav_my_courses": "マイコース",
        "nav_tracking": "必須コース管理",
        "nav_settings": "設定と権限",
        "nav_preferences": "言語とプロフィール",
        "academy_badge": "ラーニングアカデミー",
        "courses_hero_title": "体系的技術コース",
        "search_btn": "検索",
        "open_course": "コースを開く",
        "view_certificate": "証明書を表示",
        "download_pdf_cert": "PDF証明書をダウンロード",
        "certificate_title": "修了証明書",
        "course_syllabus": "コースシラバス",
        "video_lessons": "動画レッスン & SOP",
        "tud_book": "アーキテクチャ解説書 (TUD)",
        "audio_briefing": "音声概要",
        "flashcards": "フラッシュカード",
        "visual_gallery": "ビジュアルギャラリー",
        "cert_exam": "認定試験",
        "dub_enable": "選択した言語で再生",
        "preferences_title": "言語とユーザー設定",
        "save_language": "言語設定を保存",
        "platform_default_lang": "プラットフォームの既定言語",
    },
    "zh-CN": {
        "nav_workspaces": "工作区",
        "nav_courses": "课程",
        "nav_my_courses": "我的课程",
        "nav_tracking": "必修课追踪",
        "nav_settings": "系统设置与角色",
        "nav_preferences": "语言与个人设置",
        "academy_badge": "学习学院",
        "courses_hero_title": "结构化技术课程",
        "search_btn": "搜索",
        "open_course": "打开课程",
        "view_certificate": "查看证书",
        "download_pdf_cert": "下载 PDF 证书",
        "certificate_title": "结业证书",
        "course_syllabus": "课程大纲",
        "video_lessons": "视频课程与 SOP",
        "tud_book": "技术架构手册 (TUD)",
        "audio_briefing": "语音概览",
        "flashcards": "记忆闪卡",
        "visual_gallery": "技术图库",
        "cert_exam": "认证考试",
        "dub_enable": "使用所选语言收听",
        "preferences_title": "语言与用户偏好",
        "save_language": "保存语言设置",
        "platform_default_lang": "平台默认语言",
    },
    "ko": {
        "nav_workspaces": "워크스페이스",
        "nav_courses": "코스",
        "nav_my_courses": "내 코스",
        "nav_tracking": "필수 과정 추적",
        "nav_settings": "설정 및 역할",
        "nav_preferences": "언어 및 프로필",
        "academy_badge": "러닝 아카데미",
        "courses_hero_title": "체계적 기술 강좌",
        "open_course": "강좌 열기",
        "view_certificate": "수료증 보기",
        "download_pdf_cert": "PDF 수료증 다운로드",
        "certificate_title": "수료 인증서",
        "dub_enable": "선택한 언어로 듣기",
        "preferences_title": "언어 및 사용자 환경설정",
        "save_language": "언어 저장",
    },
    "ar": {
        "nav_workspaces": "مساحات العمل",
        "nav_courses": "الدورات",
        "nav_my_courses": "دوراتي",
        "nav_tracking": "تتبع الدورات الإلزامية",
        "nav_settings": "الإعدادات والأدوار",
        "nav_preferences": "اللغة والملف الشخصي",
        "academy_badge": "أكاديمية التعلم",
        "courses_hero_title": "الدورات التقنية المنظمة",
        "open_course": "فتح الدورة",
        "view_certificate": "عرض الشهادة",
        "download_pdf_cert": "تحميل الشهادة PDF",
        "certificate_title": "شهادة إتمام",
        "dub_enable": "الاستماع باللغة المختارة",
        "preferences_title": "اللغة وتفضيلات المستخدم",
        "save_language": "حفظ اللغة",
    },
    "it": {
        "nav_workspaces": "Spazi di lavoro",
        "nav_courses": "Corsi",
        "nav_my_courses": "I Miei Corsi",
        "nav_preferences": "Lingua e Profilo",
        "courses_hero_title": "Corsi Tecnici Strutturati",
        "open_course": "Apri Corso",
        "dub_enable": "Ascolta nella Lingua Scelta",
        "preferences_title": "Lingua e Preferenze",
        "save_language": "Salva Lingua",
    },
    "nl": {
        "nav_workspaces": "Werkruimtes",
        "nav_courses": "Cursussen",
        "nav_my_courses": "Mijn Cursussen",
        "nav_preferences": "Taal & Profiel",
        "courses_hero_title": "Gestructureerde Technische Cursussen",
        "open_course": "Open Cursus",
        "dub_enable": "Luister in Gekozen Taal",
        "preferences_title": "Taal & Voorkeuren",
        "save_language": "Taal Opslaan",
    },
}


def normalize_language_code(code: Optional[str]) -> str:
    raw = (code or "").strip()
    if not raw or raw.lower() == "auto":
        return "en"
    if raw in LANGUAGE_MAP:
        return raw
    lower = raw.lower()
    base = lower.split("-")[0]
    for k in LANGUAGE_MAP:
        if k.lower() == lower or k.lower() == base:
            return k
    return "en"


def get_language_meta(code: Optional[str]) -> Dict[str, Any]:
    norm = normalize_language_code(code)
    return dict(LANGUAGE_MAP.get(norm, LANGUAGE_MAP["en"]))


def get_ui_strings(code: Optional[str]) -> Dict[str, str]:
    norm = normalize_language_code(code)
    merged = dict(_UI_BASE_EN)
    merged.update(UI_TRANSLATIONS.get(norm, {}))
    return merged


def get_active_language_code(user=None, request=None) -> str:
    """Resolve effective language: ?lang= override -> UserProfile.preferred_language -> session -> platform default."""
    if request is not None:
        q_lang = (request.GET.get("lang") or "").strip()
        if q_lang and (q_lang in LANGUAGE_MAP or q_lang.lower() in {k.lower() for k in LANGUAGE_MAP}):
            return normalize_language_code(q_lang)

    target_user = user if user is not None else getattr(request, "user", None)
    if target_user is not None and getattr(target_user, "is_authenticated", False):
        try:
            prof = getattr(target_user, "profile", None)
            if prof and prof.preferred_language and prof.preferred_language != "auto":
                return normalize_language_code(prof.preferred_language)
        except Exception:
            pass

    if request is not None and hasattr(request, "session"):
        sess_lang = (request.session.get("ltss_lang") or "").strip()
        if sess_lang:
            return normalize_language_code(sess_lang)

    default_cfg = (get_setting("default_language", "en") or "en").strip()
    return normalize_language_code(default_cfg)


def set_user_language(user, code: str, request=None) -> str:
    norm = normalize_language_code(code)
    if user is not None and getattr(user, "is_authenticated", False):
        from core.models import UserProfile

        prof, _ = UserProfile.objects.get_or_create(user=user)
        prof.preferred_language = norm
        prof.save(update_fields=["preferred_language"])
    if request is not None and hasattr(request, "session"):
        request.session["ltss_lang"] = norm
    return norm


def _hash_payload(payload: str, prefix: str = "") -> str:
    raw = f"{prefix}::{payload}".encode("utf-8", errors="ignore")
    return hashlib.sha256(raw).hexdigest()


_DB_CACHE_LOCK = threading.Lock()


def _is_in_memory_db() -> bool:
    try:
        from django.db import connection

        name = str(connection.settings_dict.get("NAME") or "")
        return name == ":memory:" or name.startswith("file:memorydb")
    except Exception:
        return False


def _cache_get(content_hash: str, target_lang: str) -> Optional[str]:
    from core.models import TranslationCache

    try:
        with _DB_CACHE_LOCK:
            row = TranslationCache.objects.filter(
                content_hash=content_hash, target_language=target_lang
            ).first()
            return row.translated_text if row else None
    except Exception:
        return None


def _cache_set(content_hash: str, target_lang: str, kind: str, translated_text: str) -> None:
    if not translated_text:
        return
    from core.models import TranslationCache

    try:
        with _DB_CACHE_LOCK:
            TranslationCache.objects.update_or_create(
                content_hash=content_hash,
                target_language=target_lang,
                defaults={"content_kind": kind[:40], "translated_text": translated_text},
            )
    except Exception:
        pass


def translate_markdown_network_only(text: str, target_lang: str) -> Optional[str]:
    """Pure HTTP Gemini translation (ZERO DB queries; safe for ThreadPoolExecutor workers)."""
    norm = normalize_language_code(target_lang)
    if not text or not text.strip() or _should_skip_english_api_call(text, norm) or not _has_gemini_key():
        return None
    lang_meta = get_language_meta(norm)
    protected, tokens = _protect_code_and_media(text)
    prompt = f"""Translate the following Markdown technical documentation accurately into {lang_meta['english_name']} ({lang_meta['native_name']}).

CRITICAL PRESERVATION RULES:
1. Keep ALL placeholder tokens like [[LTSS_CODE_0]], [[LTSS_IMG_1]] EXACTLY unchanged on their exact lines.
2. Keep Markdown formatting (# headings, tables |---|---|, bold **...**, lists, blockquotes >) clean and valid.
3. Preserve exact technical product names, API endpoints, CLI flags, inline `code`, and file paths verbatim.
4. Return ONLY the translated Markdown without extra preamble or wrapping code fences.

SOURCE MARKDOWN:
{protected[:55000]}
"""
    try:
        from app.services.gemini_service import call_gemini_rest
        from app.services.mermaid_service import sanitize_markdown_mermaid

        translated_raw, _ = call_gemini_rest(
            [{"text": prompt}], requested_model=TRANSLATION_FAST_MODEL
        )
        restored = _restore_tokens((translated_raw or "").strip(), tokens)
        if restored:
            return sanitize_markdown_mermaid(restored)
    except Exception:
        pass
    return None


def translate_string_batch_network_only(items: List[str], target_lang: str) -> Optional[List[str]]:
    """Pure HTTP Gemini JSON array translation (ZERO DB queries; safe for ThreadPoolExecutor)."""
    norm = normalize_language_code(target_lang)
    if not items or _should_skip_english_api_call(" ".join(items[:8]), norm) or not _has_gemini_key():
        return None
    lang_meta = get_language_meta(norm)
    serialized = json.dumps(items, ensure_ascii=False)
    prompt = f"""Translate EVERY string in this JSON array into {lang_meta['english_name']} ({lang_meta['native_name']}).
Return ONLY a valid JSON array of the EXACT SAME LENGTH ({len(items)} elements), preserving technical terms, code snippets, and placeholders accurately.

INPUT JSON ARRAY:
{serialized[:45000]}
"""
    try:
        from app.services.gemini_service import call_gemini_rest

        raw_res, _ = call_gemini_rest(
            [{"text": prompt}],
            requested_model=TRANSLATION_FAST_MODEL,
            response_mime_type="application/json",
        )
        parsed = _extract_json_payload(raw_res)
        if isinstance(parsed, list) and len(parsed) == len(items):
            return [str(x) for x in parsed]
    except Exception:
        pass
    return None


def _has_gemini_key() -> bool:
    try:
        return bool((get_setting("gemini_api_key") or "").strip())
    except Exception:
        return False


def _protect_code_and_media(md_text: str):
    """Replace fenced code blocks & /media/db/ images with tokens so code stays verbatim across translation."""
    tokens: Dict[str, str] = {}

    def _sub_block(match):
        key = f"[[LTSS_CODE_{len(tokens)}]]"
        tokens[key] = match.group(0)
        return key

    protected = re.sub(r"```[\s\S]*?```", _sub_block, md_text or "")

    def _sub_img(match):
        key = f"[[LTSS_IMG_{len(tokens)}]]"
        tokens[key] = match.group(0)
        return key

    protected = re.sub(r"!\[[^\]]*\]\(/media/db/[^)]+\)", _sub_img, protected)
    return protected, tokens


def _restore_tokens(text: str, tokens: Dict[str, str]) -> str:
    restored = text
    for k, orig in tokens.items():
        restored = restored.replace(k, orig)
    return restored


def _extract_json_payload(raw_text: str):
    clean = (raw_text or "").strip()
    if clean.startswith("```"):
        clean = re.sub(r"^```(?:json)?\s*", "", clean)
        clean = re.sub(r"\s*```$", "", clean)
    try:
        return json.loads(clean)
    except Exception:
        match = re.search(r"(\[[\s\S]*\]|\{[\s\S]*\})", clean)
        if not match:
            return None
        try:
            return json.loads(re.sub(r",\s*([\]\}])", r"\1", match.group(0)))
        except Exception:
            return None


def seed_markdown_translation(text: str, lang_code: str, kind: str = "markdown") -> None:
    """Pre-seed TranslationCache for natively generated documents so viewing in that language is an instant hit."""
    norm = normalize_language_code(lang_code)
    if text and text.strip():
        _cache_set(_hash_payload(text, prefix=f"md:{kind}"), norm, kind, text)


def _should_skip_english_api_call(sample_text: str, target_lang: str) -> bool:
    if target_lang != "en":
        return False
    default_lang = normalize_language_code(get_setting("default_language", "en") or "en")
    if default_lang != "en":
        return False
    return not any(ord(ch) > 127 for ch in (sample_text or "")[:1500])


_IN_FLIGHT_GUARD_LOCK = threading.Lock()
_IN_FLIGHT_EVENTS: Dict[str, threading.Event] = {}


def _acquire_translation_slot(key: str):
    """Deduplicate concurrent identical translation calls across views and background warmers."""
    wait_ev = None
    with _IN_FLIGHT_GUARD_LOCK:
        existing = _IN_FLIGHT_EVENTS.get(key)
        if existing is not None:
            wait_ev = existing
        else:
            ev = threading.Event()
            _IN_FLIGHT_EVENTS[key] = ev
            return ev, True
    wait_ev.wait(timeout=45.0)
    return None, False


def _release_translation_slot(key: str, ev: Optional[threading.Event]) -> None:
    if ev is None:
        return
    with _IN_FLIGHT_GUARD_LOCK:
        _IN_FLIGHT_EVENTS.pop(key, None)
        ev.set()


def needs_translation_api(text: str, target_lang: str, prefix: str = "md:markdown") -> bool:
    """Return True only when text needs an uncached translation request."""
    norm = normalize_language_code(target_lang)
    if not text or not text.strip():
        return False
    if _should_skip_english_api_call(text, norm) or not _has_gemini_key():
        return False
    chash = _hash_payload(text, prefix=prefix)
    return _cache_get(chash, norm) is None


def translate_markdown_cached(
    text: str,
    target_lang: str,
    kind: str = "markdown",
    cache_only: bool = False,
) -> str:
    """Translate Markdown document cleanly while preserving code blocks and /media/db/ screenshots."""
    norm = normalize_language_code(target_lang)
    if not text or not text.strip():
        return text or ""

    chash = _hash_payload(text, prefix=f"md:{kind}")
    cached = _cache_get(chash, norm)
    if cached is not None:
        return cached

    if cache_only or _should_skip_english_api_call(text, norm) or not _has_gemini_key():
        return text

    slot_key = f"{chash}:{norm}"
    ev, is_leader = _acquire_translation_slot(slot_key)
    if not is_leader:
        cached_after = _cache_get(chash, norm)
        return cached_after if cached_after is not None else text

    try:
        lang_meta = get_language_meta(norm)
        protected, tokens = _protect_code_and_media(text)
        prompt = f"""Translate the following Markdown technical documentation accurately into {lang_meta['english_name']} ({lang_meta['native_name']}).

CRITICAL PRESERVATION RULES:
1. Keep ALL placeholder tokens like [[LTSS_CODE_0]], [[LTSS_IMG_1]] EXACTLY unchanged on their exact lines.
2. Keep Markdown formatting (# headings, tables |---|---|, bold **...**, lists, blockquotes >) clean and valid.
3. Preserve exact technical product names, API endpoints, CLI flags, inline `code`, and file paths verbatim.
4. Return ONLY the translated Markdown without extra preamble or wrapping code fences.

SOURCE MARKDOWN:
{protected[:55000]}
"""
        from app.services.gemini_service import call_gemini_rest
        from app.services.mermaid_service import sanitize_markdown_mermaid

        translated_raw, _ = call_gemini_rest(
            [{"text": prompt}], requested_model=TRANSLATION_FAST_MODEL
        )
        restored = _restore_tokens((translated_raw or "").strip(), tokens)
        if restored:
            final_md = sanitize_markdown_mermaid(restored)
            _cache_set(chash, norm, kind, final_md)
            return final_md
    except Exception:
        pass
    finally:
        _release_translation_slot(slot_key, ev)
    return text


def translate_plain_text_cached(
    text: str,
    target_lang: str,
    kind: str = "text",
    cache_only: bool = False,
) -> str:
    norm = normalize_language_code(target_lang)
    if not text or not text.strip():
        return text or ""
    chash = _hash_payload(text, prefix=f"txt:{kind}")
    cached = _cache_get(chash, norm)
    if cached is not None:
        return cached
    if cache_only or _should_skip_english_api_call(text, norm) or not _has_gemini_key():
        return text

    slot_key = f"{chash}:{norm}"
    ev, is_leader = _acquire_translation_slot(slot_key)
    if not is_leader:
        cached_after = _cache_get(chash, norm)
        return cached_after if cached_after is not None else text

    lang_meta = get_language_meta(norm)
    prompt = (
        f"Translate the concise text below into {lang_meta['english_name']} ({lang_meta['native_name']}). "
        f"Preserve technical product names and return ONLY the translated text.\n\n{text[:4000]}"
    )
    try:
        from app.services.gemini_service import call_gemini_rest

        res, _ = call_gemini_rest([{"text": prompt}], requested_model=TRANSLATION_FAST_MODEL)
        cleaned = (res or "").strip()
        if cleaned:
            _cache_set(chash, norm, kind, cleaned)
            return cleaned
    except Exception:
        pass
    finally:
        _release_translation_slot(slot_key, ev)
    return text


def _translate_string_batch(
    items: List[str],
    target_lang: str,
    kind: str = "batch",
    cache_only: bool = False,
) -> List[str]:
    norm = normalize_language_code(target_lang)
    if not items:
        return []

    serialized = json.dumps(items, ensure_ascii=False)
    chash = _hash_payload(serialized, prefix=f"batch:{kind}")
    cached = _cache_get(chash, norm)
    if cached is not None:
        try:
            parsed = json.loads(cached)
            if isinstance(parsed, list) and len(parsed) == len(items):
                return [str(x) for x in parsed]
        except Exception:
            pass

    if cache_only or _should_skip_english_api_call(" ".join(items[:8]), norm) or not _has_gemini_key():
        return list(items)

    slot_key = f"{chash}:{norm}"
    ev, is_leader = _acquire_translation_slot(slot_key)
    if not is_leader:
        cached_after = _cache_get(chash, norm)
        if cached_after is not None:
            try:
                parsed = json.loads(cached_after)
                if isinstance(parsed, list) and len(parsed) == len(items):
                    return [str(x) for x in parsed]
            except Exception:
                pass
        return list(items)

    lang_meta = get_language_meta(norm)
    prompt = f"""Translate EVERY string in this JSON array into {lang_meta['english_name']} ({lang_meta['native_name']}).
Return ONLY a valid JSON array of the EXACT SAME LENGTH ({len(items)} elements), preserving technical terms, code snippets, and placeholders accurately.

INPUT JSON ARRAY:
{serialized[:45000]}
"""
    try:
        from app.services.gemini_service import call_gemini_rest

        raw_res, _ = call_gemini_rest(
            [{"text": prompt}],
            requested_model=TRANSLATION_FAST_MODEL,
            response_mime_type="application/json",
        )
        parsed = _extract_json_payload(raw_res)
        if isinstance(parsed, list) and len(parsed) == len(items):
            out = [str(x) for x in parsed]
            _cache_set(chash, norm, kind, json.dumps(out, ensure_ascii=False))
            return out
    except Exception:
        pass
    finally:
        _release_translation_slot(slot_key, ev)
    return list(items)


def batch_translate_labels_cached(
    labels: List[str],
    target_lang: str,
    kind: str = "ui_labels",
    cache_only: bool = False,
) -> Dict[str, str]:
    """Resolve a map {orig_label -> translated_label} using 1 bulk SQLite lookup + 1 batched API call."""
    norm = normalize_language_code(target_lang)
    unique = []
    seen = set()
    for lbl in labels:
        s = (lbl or "").strip()
        if s and s not in seen:
            seen.add(s)
            unique.append(s)
    if not unique:
        return {}

    from core.models import TranslationCache

    hash_to_orig = {_hash_payload(s, prefix=f"txt:{kind}"): s for s in unique}
    existing_rows = TranslationCache.objects.filter(
        content_hash__in=list(hash_to_orig.keys()),
        target_language=norm,
    ).values_list("content_hash", "translated_text")

    out: Dict[str, str] = {s: s for s in unique}
    hit_hashes = set()
    for chash, trans_txt in existing_rows:
        orig = hash_to_orig.get(chash)
        if orig and trans_txt:
            out[orig] = trans_txt
            hit_hashes.add(chash)

    missing = [orig for h, orig in hash_to_orig.items() if h not in hit_hashes]
    if (
        cache_only
        or not missing
        or _should_skip_english_api_call(" ".join(missing[:8]), norm)
        or not _has_gemini_key()
    ):
        return out

    translated_missing = _translate_string_batch(missing, norm, kind=kind, cache_only=False)
    for orig, tr in zip(missing, translated_missing):
        if tr:
            out[orig] = tr
            _cache_set(_hash_payload(orig, prefix=f"txt:{kind}"), norm, kind, tr)
    return out


def _format_vtt_ts(seconds: float) -> str:
    sec = max(0.0, float(seconds or 0.0))
    hrs = int(sec // 3600)
    mins = int((sec % 3600) // 60)
    rem = sec % 60
    whole = int(rem)
    ms = int(round((rem - whole) * 1000))
    if ms >= 1000:
        whole += 1
        ms = 0
    return f"{hrs:02d}:{mins:02d}:{whole:02d}.{ms:03d}"


def translate_segments_cached(segments: List[Any], target_lang: str) -> List[Dict[str, Any]]:
    """Return normalized transcript segment dicts translated into target_lang (cached in DB)."""
    normalized: List[Dict[str, Any]] = []
    for seg in segments or []:
        if isinstance(seg, dict):
            normalized.append(
                {
                    "timestamp_seconds": float(seg.get("timestamp_seconds", 0.0) or 0.0),
                    "timestamp_formatted": str(seg.get("timestamp_formatted") or "00:00"),
                    "speaker": str(seg.get("speaker") or "Instructor"),
                    "text": str(seg.get("text") or "").strip(),
                }
            )
        else:
            normalized.append(
                {
                    "timestamp_seconds": float(getattr(seg, "timestamp_seconds", 0.0) or 0.0),
                    "timestamp_formatted": str(getattr(seg, "timestamp_formatted", "00:00") or "00:00"),
                    "speaker": str(getattr(seg, "speaker", "Instructor") or "Instructor"),
                    "text": str(getattr(seg, "text", "") or "").strip(),
                }
            )

    normalized.sort(key=lambda s: s["timestamp_seconds"])
    if not normalized:
        return []

    norm = normalize_language_code(target_lang)
    texts = [s["text"] for s in normalized]
    # Translate in chunks of 40 lines for reliability
    translated_texts: List[str] = []
    for i in range(0, len(texts), 40):
        chunk = texts[i : i + 40]
        translated_texts.extend(_translate_string_batch(chunk, norm, kind="transcript_cues"))

    out = []
    for s, t_txt in zip(normalized, translated_texts):
        row = dict(s)
        row["text"] = t_txt or s["text"]
        out.append(row)
    return out


def build_video_dub_cues(translated_segments: List[Dict[str, Any]], total_duration_sec: float = 0.0) -> List[Dict[str, Any]]:
    """Build synchronized start/end cues for HTML5 Web Speech audio dubbing."""
    if not translated_segments:
        return []
    cues = []
    n = len(translated_segments)
    for i, seg in enumerate(translated_segments):
        start = max(0.0, float(seg.get("timestamp_seconds", 0.0) or 0.0))
        if i + 1 < n:
            nxt = float(translated_segments[i + 1].get("timestamp_seconds", start + 8.0) or (start + 8.0))
            end = max(start + 2.5, nxt - 0.15)
        else:
            fallback_end = total_duration_sec if total_duration_sec > start + 2.0 else start + 12.0
            end = max(start + 4.0, fallback_end)
        txt = (seg.get("text") or "").strip()
        if txt:
            cues.append(
                {
                    "index": len(cues),
                    "start": round(start, 2),
                    "end": round(end, 2),
                    "timestamp": seg.get("timestamp_formatted") or "00:00",
                    "speaker": seg.get("speaker") or "Instructor",
                    "text": txt,
                }
            )
    return cues


def build_webvtt_subtitles(translated_segments: List[Dict[str, Any]], total_duration_sec: float = 0.0) -> str:
    """Format translated transcript cues as standard WebVTT subtitle file for HTML5 <video><track>."""
    cues = build_video_dub_cues(translated_segments, total_duration_sec=total_duration_sec)
    lines = ["WEBVTT", ""]
    for cue in cues:
        lines.append(f"{_format_vtt_ts(cue['start'])} --> {_format_vtt_ts(cue['end'])}")
        lines.append(f"{cue['speaker']}: {cue['text']}")
        lines.append("")
    return "\n".join(lines)


def translate_assessment_questions_cached(questions: List[Dict[str, Any]], target_lang: str) -> List[Dict[str, Any]]:
    """Translate assessment questions/options/rationale cleanly while preserving numeric answer keys."""
    if not questions:
        return []
    norm = normalize_language_code(target_lang)
    serialized = json.dumps(questions, ensure_ascii=False)
    chash = _hash_payload(serialized, prefix="assessment_q")
    cached = _cache_get(chash, norm)
    if cached is not None:
        try:
            parsed = json.loads(cached)
            if isinstance(parsed, list) and len(parsed) == len(questions):
                return parsed
        except Exception:
            pass

    if _should_skip_english_api_call(serialized, norm) or not _has_gemini_key():
        return questions

    # Flatten translatable fields in order so numeric correct_answer/correct_matches cannot corrupt!
    strings_to_translate: List[str] = []
    for q in questions:
        strings_to_translate.append(str(q.get("topic") or ""))
        strings_to_translate.append(str(q.get("scenario") or ""))
        strings_to_translate.append(str(q.get("question") or ""))
        strings_to_translate.append(str(q.get("explanation") or ""))
        strings_to_translate.append(str(q.get("source_ref") or ""))
        for opt in q.get("options") or []:
            strings_to_translate.append(str(opt))
        for left in q.get("left_items") or []:
            strings_to_translate.append(str(left))
        for right in q.get("right_items") or []:
            strings_to_translate.append(str(right))

    translated_flat = _translate_string_batch(strings_to_translate, norm, kind="assessment_fields")
    if len(translated_flat) != len(strings_to_translate):
        return questions

    pos = 0
    translated_qs: List[Dict[str, Any]] = []
    for q in questions:
        nq = dict(q)
        nq["topic"] = translated_flat[pos]; pos += 1
        nq["scenario"] = translated_flat[pos]; pos += 1
        nq["question"] = translated_flat[pos]; pos += 1
        nq["explanation"] = translated_flat[pos]; pos += 1
        nq["source_ref"] = translated_flat[pos]; pos += 1
        if "options" in q and q.get("options") is not None:
            cnt = len(q["options"])
            nq["options"] = translated_flat[pos : pos + cnt]
            pos += cnt
        if "left_items" in q and q.get("left_items") is not None:
            cnt = len(q["left_items"])
            nq["left_items"] = translated_flat[pos : pos + cnt]
            pos += cnt
        if "right_items" in q and q.get("right_items") is not None:
            cnt = len(q["right_items"])
            nq["right_items"] = translated_flat[pos : pos + cnt]
            pos += cnt
        translated_qs.append(nq)

    _cache_set(chash, norm, "assessment_q", json.dumps(translated_qs, ensure_ascii=False))
    return translated_qs


def translate_flashcards_cached(
    cards: List[Dict[str, Any]],
    target_lang: str,
    cache_only: bool = False,
) -> List[Dict[str, Any]]:
    if not cards:
        return []
    norm = normalize_language_code(target_lang)
    serialized = json.dumps(cards, ensure_ascii=False)
    chash = _hash_payload(serialized, prefix="flashcards")
    cached = _cache_get(chash, norm)
    if cached is not None:
        try:
            parsed = json.loads(cached)
            if isinstance(parsed, list) and len(parsed) == len(cards):
                return parsed
        except Exception:
            pass

    if cache_only or _should_skip_english_api_call(serialized, norm) or not _has_gemini_key():
        return cards

    flat: List[str] = []
    for c in cards:
        flat.extend([str(c.get("topic") or ""), str(c.get("front") or ""), str(c.get("back") or ""), str(c.get("hint") or "")])
    t_flat = _translate_string_batch(flat, norm, kind="flashcard_fields", cache_only=False)
    if len(t_flat) != len(flat):
        return cards

    out: List[Dict[str, Any]] = []
    pos = 0
    for c in cards:
        nc = dict(c)
        nc["topic"] = t_flat[pos]
        nc["front"] = t_flat[pos + 1]
        nc["back"] = t_flat[pos + 2]
        nc["hint"] = t_flat[pos + 3]
        pos += 4
        out.append(nc)

    _cache_set(chash, norm, "flashcards", json.dumps(out, ensure_ascii=False))
    return out


def translate_audio_overview_cached(
    audio_overview: Dict[str, Any],
    target_lang: str,
    cache_only: bool = False,
) -> Dict[str, Any]:
    if not audio_overview:
        return {}
    norm = normalize_language_code(target_lang)
    serialized = json.dumps(audio_overview, ensure_ascii=False)
    chash = _hash_payload(serialized, prefix="audio_overview")
    cached = _cache_get(chash, norm)
    if cached is not None:
        try:
            parsed = json.loads(cached)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass

    if cache_only or _should_skip_english_api_call(serialized, norm) or not _has_gemini_key():
        return audio_overview

    chapters = audio_overview.get("chapters") or []
    flat = [str(audio_overview.get("title") or ""), str(audio_overview.get("summary") or "")]
    for ch in chapters:
        flat.extend([str(ch.get("speaker") or ""), str(ch.get("heading") or ""), str(ch.get("text") or "")])

    t_flat = _translate_string_batch(flat, norm, kind="audio_overview_fields", cache_only=False)
    if len(t_flat) != len(flat):
        return audio_overview

    out = dict(audio_overview)
    out["title"] = t_flat[0]
    out["summary"] = t_flat[1]
    pos = 2
    t_chaps = []
    for ch in chapters:
        nch = dict(ch)
        nch["speaker"] = t_flat[pos]
        nch["heading"] = t_flat[pos + 1]
        nch["text"] = t_flat[pos + 2]
        pos += 3
        t_chaps.append(nch)
    out["chapters"] = t_chaps

    _cache_set(chash, norm, "audio_overview", json.dumps(out, ensure_ascii=False))
    return out


def translate_course_metadata_cached(
    title: str,
    description: str,
    domain: str,
    target_lang: str,
    cache_only: bool = False,
) -> Dict[str, str]:
    norm = normalize_language_code(target_lang)
    res = _translate_string_batch(
        [title or "", description or "", domain or ""],
        norm,
        kind="course_meta",
        cache_only=cache_only,
    )
    if len(res) == 3:
        return {"title": res[0], "description": res[1], "domain": res[2]}
    return {"title": title or "", "description": description or "", "domain": domain or ""}


def batch_translate_course_cards(
    courses: List[Any],
    target_lang: str,
    cache_only: bool = False,
) -> Dict[int, Dict[str, str]]:
    """Translate metadata for all catalog courses in one batch (or instant SQLite lookup)."""
    norm = normalize_language_code(target_lang)
    result: Dict[int, Dict[str, str]] = {}
    if not courses:
        return result

    from core.models import TranslationCache

    hash_map = {}
    for c in courses:
        serialized = json.dumps([c.title or "", c.description or "", c.domain or ""], ensure_ascii=False)
        hash_map[_hash_payload(serialized, prefix="batch:course_meta")] = c

    existing = TranslationCache.objects.filter(
        content_hash__in=list(hash_map.keys()), target_language=norm
    ).values_list("content_hash", "translated_text")

    hit_cids = set()
    for chash, t_json in existing:
        c = hash_map.get(chash)
        if not c:
            continue
        try:
            vals = json.loads(t_json)
            if isinstance(vals, list) and len(vals) == 3:
                result[c.id] = {"title": vals[0], "description": vals[1], "domain": vals[2]}
                hit_cids.add(c.id)
        except Exception:
            pass

    missing = [c for c in courses if c.id not in hit_cids]
    for c in missing:
        result[c.id] = {
            "title": c.title or "",
            "description": c.description or "",
            "domain": c.domain or "",
        }

    if cache_only or not missing or not _has_gemini_key():
        return result

    flat_missing: List[str] = []
    need_tx = []
    for c in missing:
        sample = f"{c.title} {c.description} {c.domain}"
        if not _should_skip_english_api_call(sample, norm):
            need_tx.append(c)
            flat_missing.extend([c.title or "", c.description or "", c.domain or ""])

    if not need_tx:
        return result

    translated_flat = _translate_string_batch(flat_missing, norm, kind="catalog_batch", cache_only=False)
    if len(translated_flat) == len(flat_missing):
        for idx, c in enumerate(need_tx):
            base = idx * 3
            vals = [translated_flat[base], translated_flat[base + 1], translated_flat[base + 2]]
            result[c.id] = {"title": vals[0], "description": vals[1], "domain": vals[2]}
            per_hash = _hash_payload(
                json.dumps([c.title or "", c.description or "", c.domain or ""], ensure_ascii=False),
                prefix="batch:course_meta",
            )
            _cache_set(per_hash, norm, "course_meta", json.dumps(vals, ensure_ascii=False))
    return result


def prewarm_course_translations_async(course_id: int, target_lang: str, priority_step_key: str = "") -> None:
    """Quietly pre-translate & cache all steps of a course using pure-HTTP threads + single-thread DB save."""
    norm = normalize_language_code(target_lang)
    if not _has_gemini_key() or _is_in_memory_db():
        return

    def _worker():
        from django.db import close_old_connections
        from core.models import Course, TranslationCache
        from core.services.course_builder import hydrate_frozen_course_modules

        try:
            close_old_connections()
            course = Course.objects.select_related("workspace").filter(id=course_id).first()
            if not course:
                return
            modules, _ = hydrate_frozen_course_modules(course)
            ordered_mods = list(modules)
            if priority_step_key:
                ordered_mods.sort(key=lambda m: 0 if m.get("step_key") == priority_step_key else 1)

            # Collect missing markdowns cleanly on this thread before launching pure-HTTP pool
            pending_mds = []
            for m in ordered_mods:
                for field, kind in (
                    ("sop_content_snapshot", "sop"),
                    ("transcript_content_snapshot", "transcript"),
                    ("content_snapshot", "tud"),
                ):
                    txt = m.get(field)
                    if txt and needs_translation_api(txt, norm, prefix=f"md:{kind}"):
                        pending_mds.append((txt, kind, _hash_payload(txt, prefix=f"md:{kind}")))

            meta_pair = ([course.title or "", course.description or "", course.domain or ""], "course_meta")
            meta_hash = _hash_payload(json.dumps(meta_pair[0], ensure_ascii=False), prefix="batch:course_meta")
            need_meta = _cache_get(meta_hash, norm) is None

            if not pending_mds and not need_meta:
                return

            done_mds = []
            done_meta = None
            with ThreadPoolExecutor(max_workers=4) as pool:
                f_meta = pool.submit(translate_string_batch_network_only, meta_pair[0], norm) if need_meta else None
                f_mds = [(h, k, pool.submit(translate_markdown_network_only, txt, norm)) for txt, k, h in pending_mds]
                if f_meta:
                    try:
                        done_meta = f_meta.result(timeout=45)
                    except Exception:
                        pass
                for h, k, fut in f_mds:
                    try:
                        res = fut.result(timeout=60)
                        if res:
                            done_mds.append((h, k, res))
                    except Exception:
                        pass

            if done_meta and len(done_meta) == 3:
                _cache_set(meta_hash, norm, "course_meta", json.dumps(done_meta, ensure_ascii=False))
            for h, k, res in done_mds:
                _cache_set(h, norm, k, res)
        except Exception:
            pass
        finally:
            try:
                close_old_connections()
            except Exception:
                pass

    threading.Thread(target=_worker, daemon=True).start()


def prewarm_language_switch_async(user_id: Optional[int], target_lang: str) -> None:
    """When a user picks a new language, quietly warm catalog & active course."""
    norm = normalize_language_code(target_lang)
    if not _has_gemini_key() or _is_in_memory_db():
        return

    def _worker():
        from django.db import close_old_connections
        from core.models import Course, CourseProgress

        try:
            close_old_connections()
            published = list(Course.objects.filter(is_published=True).order_by("-updated_at")[:8])
            if published:
                batch_translate_course_cards(published, norm, cache_only=False)
            if user_id:
                recent_prog = (
                    CourseProgress.objects.filter(user_id=user_id)
                    .order_by("-updated_at")
                    .first()
                )
                if recent_prog:
                    prewarm_course_translations_async(
                        recent_prog.course_id, norm, priority_step_key=recent_prog.current_step or ""
                    )
        except Exception:
            pass
        finally:
            try:
                close_old_connections()
            except Exception:
                pass

    threading.Thread(target=_worker, daemon=True).start()
