(function () {
  'use strict';

  var STORAGE_KEY = 'autostore_lang';
  var AI_LANG_KEY = 'ai_lang';

  var LANGUAGES = [
    { code: 'en', name: 'English', native: 'English', speech: 'en-US', dir: 'ltr' },
    { code: 'bn', name: 'Bengali', native: 'বাংলা', speech: 'bn-BD', dir: 'ltr' },
    { code: 'hi', name: 'Hindi', native: 'हिन्दी', speech: 'hi-IN', dir: 'ltr' },
    { code: 'ar', name: 'Arabic', native: 'العربية', speech: 'ar-SA', dir: 'rtl' },
    { code: 'ur', name: 'Urdu', native: 'اردو', speech: 'ur-PK', dir: 'rtl' },
    { code: 'id', name: 'Indonesian', native: 'Bahasa Indonesia', speech: 'id-ID', dir: 'ltr' },
    { code: 'es', name: 'Spanish', native: 'Español', speech: 'es-ES', dir: 'ltr' },
    { code: 'fr', name: 'French', native: 'Français', speech: 'fr-FR', dir: 'ltr' },
    { code: 'de', name: 'German', native: 'Deutsch', speech: 'de-DE', dir: 'ltr' },
    { code: 'tr', name: 'Turkish', native: 'Türkçe', speech: 'tr-TR', dir: 'ltr' },
    { code: 'ru', name: 'Russian', native: 'Русский', speech: 'ru-RU', dir: 'ltr' },
    { code: 'zh', name: 'Chinese', native: '中文', speech: 'zh-CN', dir: 'ltr' },
    { code: 'pt', name: 'Portuguese', native: 'Português', speech: 'pt-BR', dir: 'ltr' },
    { code: 'ja', name: 'Japanese', native: '日本語', speech: 'ja-JP', dir: 'ltr' },
    { code: 'ko', name: 'Korean', native: '한국어', speech: 'ko-KR', dir: 'ltr' },
    { code: 'vi', name: 'Vietnamese', native: 'Tiếng Việt', speech: 'vi-VN', dir: 'ltr' },
    { code: 'th', name: 'Thai', native: 'ไทย', speech: 'th-TH', dir: 'ltr' },
    { code: 'fa', name: 'Persian', native: 'فارسی', speech: 'fa-IR', dir: 'rtl' }
  ];

  // English canonical key -> { bn, hi, ar, ur, id, es, fr, de, tr, ru, zh, pt, ja, ko, vi, th, fa }
  var DICT = {
    // Brand / Auth / Topbar
    'Overview': { bn: 'ওভারভিউ', hi: 'अवलोकन', ar: 'نظرة عامة', ur: 'جائزہ', id: 'Ringkasan', es: 'Resumen', fr: 'Aperçu', de: 'Übersicht', tr: 'Genel Bakış', ru: 'Обзор', zh: '概览', pt: 'Visão Geral', ja: '概要', ko: '개요', vi: 'Tổng quan', th: 'ภาพรวม', fa: 'نمای کلی' },
    'Dashboard': { bn: 'ড্যাশবোর্ড', hi: 'डैशबोर्ड', ar: 'لوحة التحكم', ur: 'ڈیش بورڈ', id: 'Dasbor', es: 'Panel', fr: 'Tableau de bord', de: 'Dashboard', tr: 'Kontrol Paneli', ru: 'Панель', zh: '仪表盘', pt: 'Painel', ja: 'ダッシュボード', ko: '대시보드', vi: 'Bảng điều khiển', th: 'แดชบอร์ด', fa: 'داشبورد' },
    'Store': { bn: 'স্টোর', hi: 'स्टोर', ar: 'المتجر', ur: 'اسٹور', id: 'Toko', es: 'Tienda', fr: 'Boutique', de: 'Shop', tr: 'Mağaza', ru: 'Магазин', zh: '商店', pt: 'Loja', ja: 'ストア', ko: '스토어', vi: 'Cửa hàng', th: 'ร้านค้า', fa: 'فروشگاه' },
    'Categories': { bn: 'ক্যাটাগরি', hi: 'श्रेणियाँ', ar: 'الفئات', ur: 'زمرے', id: 'Kategori', es: 'Categorías', fr: 'Catégories', de: 'Kategorien', tr: 'Kategoriler', ru: 'Категории', zh: '分类', pt: 'Categorias', ja: 'カテゴリ', ko: '카테고리', vi: 'Danh mục', th: 'หมวดหมู่', fa: 'دسته‌بندی‌ها' },
    'Products': { bn: 'প্রোডাক্ট', hi: 'उत्पाद', ar: 'المنتجات', ur: 'مصنوعات', id: 'Produk', es: 'Productos', fr: 'Produits', de: 'Produkte', tr: 'Ürünler', ru: 'Товары', zh: '商品', pt: 'Produtos', ja: '商品', ko: '상품', vi: 'Sản phẩm', th: 'สินค้า', fa: 'محصولات' },
    'Users & Orders': { bn: 'ইউজার ও অর্ডার', hi: 'उपयोगकर्ता और ऑर्डर', ar: 'المستخدمون والطلبات', ur: 'صارفین اور آرڈرز', id: 'Pengguna & Pesanan', es: 'Usuarios y Pedidos', fr: 'Utilisateurs & Commandes', de: 'Nutzer & Bestellungen', tr: 'Kullanıcılar & Siparişler', ru: 'Пользователи и заказы', zh: '用户与订单', pt: 'Usuários e Pedidos', ja: 'ユーザーと注文', ko: '사용자 및 주문', vi: 'Người dùng & Đơn hàng', th: 'ผู้ใช้และคำสั่งซื้อ', fa: 'کاربران و سفارش‌ها' },
    'Users': { bn: 'ইউজার', hi: 'उपयोगकर्ता', ar: 'المستخدمون', ur: 'صارفین', id: 'Pengguna', es: 'Usuarios', fr: 'Utilisateurs', de: 'Benutzer', tr: 'Kullanıcılar', ru: 'Пользователи', zh: '用户', pt: 'Usuários', ja: 'ユーザー', ko: '사용자', vi: 'Người dùng', th: 'ผู้ใช้', fa: 'کاربران' },
    'Orders': { bn: 'অর্ডার', hi: 'ऑर्डर', ar: 'الطلبات', ur: 'آرڈرز', id: 'Pesanan', es: 'Pedidos', fr: 'Commandes', de: 'Bestellungen', tr: 'Siparişler', ru: 'Заказы', zh: '订单', pt: 'Pedidos', ja: '注文', ko: '주문', vi: 'Đơn hàng', th: 'คำสั่งซื้อ', fa: 'سفارش‌ها' },
    'Deposits': { bn: 'ডিপোজিট', hi: 'जमा', ar: 'الإيداعات', ur: 'ڈپازٹس', id: 'Deposit', es: 'Depósitos', fr: 'Dépôts', de: 'Einzahlungen', tr: 'Yatırımlar', ru: 'Депозиты', zh: '充值', pt: 'Depósitos', ja: '入金', ko: '입금', vi: 'Nạp tiền', th: 'ฝากเงิน', fa: 'واریزها' },
    'Tools': { bn: 'টুলস', hi: 'टूल्स', ar: 'الأدوات', ur: 'ٹولز', id: 'Alat', es: 'Herramientas', fr: 'Outils', de: 'Werkzeuge', tr: 'Araçlar', ru: 'Инструменты', zh: '工具', pt: 'Ferramentas', ja: 'ツール', ko: '도구', vi: 'Công cụ', th: 'เครื่องมือ', fa: 'ابزارها' },
    'Broadcast': { bn: 'ব্রডকাস্ট', hi: 'ब्रॉडकास्ट', ar: 'البث', ur: 'براڈکاسٹ', id: 'Siaran', es: 'Difusión', fr: 'Diffusion', de: 'Rundsendung', tr: 'Duyuru', ru: 'Рассылка', zh: '群发', pt: 'Transmissão', ja: '一斉送信', ko: '공지 전송', vi: 'Phát sóng', th: 'ประกาศ', fa: 'ارسال همگانی' },
    'Promo Codes': { bn: 'প্রোমো কোড', hi: 'प्रोमो कोड', ar: 'رموز ترويجية', ur: 'پرومو کوڈز', id: 'Kode Promo', es: 'Códigos Promo', fr: 'Codes Promo', de: 'Gutscheincodes', tr: 'Promosyon Kodları', ru: 'Промокоды', zh: '优惠码', pt: 'Cupons', ja: 'プロモコード', ko: '프로모션 코드', vi: 'Mã khuyến mãi', th: 'โค้ดส่วนลด', fa: 'کد تخفیف' },
    'Support': { bn: 'সাপোর্ট', hi: 'सहायता', ar: 'الدعم', ur: 'سپورٹ', id: 'Dukungan', es: 'Soporte', fr: 'Support', de: 'Support', tr: 'Destek', ru: 'Поддержка', zh: '客服支持', pt: 'Suporte', ja: 'サポート', ko: '고객지원', vi: 'Hỗ trợ', th: 'ฝ่ายสนับสนุน', fa: 'پشتیبانی' },
    'Bot Server': { bn: 'বট সার্ভার', hi: 'बॉट सर्वर', ar: 'خادم البوت', ur: 'بوٹ سرور', id: 'Server Bot', es: 'Servidor Bot', fr: 'Serveur Bot', de: 'Bot-Server', tr: 'Bot Sunucusu', ru: 'Сервер бота', zh: '机器人服务器', pt: 'Servidor do Bot', ja: 'ボットサーバー', ko: '봇 서버', vi: 'Máy chủ Bot', th: 'เซิร์ฟเวอร์บอท', fa: 'سرور ربات' },
    'Terminal': { bn: 'টার্মিনাল', hi: 'टर्मिनल', ar: 'الطرفية', ur: 'ٹرمینل', id: 'Terminal', es: 'Terminal', fr: 'Terminal', de: 'Terminal', tr: 'Terminal', ru: 'Терминал', zh: '终端', pt: 'Terminal', ja: 'ターミナル', ko: '터미널', vi: 'Thiết bị đầu cuối', th: 'เทอร์มินัล', fa: 'ترمینال' },
    'System': { bn: 'সিস্টেম', hi: 'सिस्टम', ar: 'النظام', ur: 'سسٹم', id: 'Sistem', es: 'Sistema', fr: 'Système', de: 'System', tr: 'Sistem', ru: 'Система', zh: '系统', pt: 'Sistema', ja: 'システム', ko: '시스템', vi: 'Hệ thống', th: 'ระบบ', fa: 'سیستم' },
    'Settings': { bn: 'সেটিংস', hi: 'सेटिंग्स', ar: 'الإعدادات', ur: 'سیٹنگز', id: 'Pengaturan', es: 'Ajustes', fr: 'Paramètres', de: 'Einstellungen', tr: 'Ayarlar', ru: 'Настройки', zh: '设置', pt: 'Configurações', ja: '設定', ko: '설정', vi: 'Cài đặt', th: 'ตั้งค่า', fa: 'تنظیمات' },
    'Logout': { bn: 'লগআউট', hi: 'लॉगआउट', ar: 'تسجيل الخروج', ur: 'لاگ آؤٹ', id: 'Keluar', es: 'Cerrar sesión', fr: 'Déconnexion', de: 'Abmelden', tr: 'Çıkış', ru: 'Выйти', zh: '退出登录', pt: 'Sair', ja: 'ログアウト', ko: '로그아웃', vi: 'Đăng xuất', th: 'ออกจากระบบ', fa: 'خروج' },
    'Search pages…': { bn: 'পেজ খুঁজুন…', hi: 'पेज खोजें…', ar: 'ابحث عن الصفحات…', ur: 'صفحات تلاش کریں…', id: 'Cari halaman…', es: 'Buscar páginas…', fr: 'Rechercher des pages…', de: 'Seiten suchen…', tr: 'Sayfa ara…', ru: 'Поиск страниц…', zh: '搜索页面…', pt: 'Buscar páginas…', ja: 'ページを検索…', ko: '페이지 검색…', vi: 'Tìm trang…', th: 'ค้นหาหน้า…', fa: 'جستجوی صفحات…' },

    // Super Admin Navigation
    'Super Admin': { bn: 'সুপার অ্যাডমিন', hi: 'सुपर एडमिन', ar: 'المشرف العام', ur: 'سپر ایڈمن', id: 'Super Admin', es: 'Super Admin', fr: 'Super Admin', de: 'Super-Admin', tr: 'Süper Yönetici', ru: 'Суперадмин', zh: '超级管理员', pt: 'Super Admin', ja: 'スーパー管理者', ko: '슈퍼 관리자', vi: 'Siêu quản trị', th: 'ผู้ดูแลระดับสูง', fa: 'مدیر کل' },
    'SaaS Business': { bn: 'SaaS বিজনেস', hi: 'SaaS व्यवसाय', ar: 'أعمال SaaS', ur: 'SaaS بزنس', id: 'Bisnis SaaS', es: 'Negocio SaaS', fr: 'Activité SaaS', de: 'SaaS-Geschäft', tr: 'SaaS İşletmesi', ru: 'SaaS-бизнес', zh: 'SaaS 业务', pt: 'Negócio SaaS', ja: 'SaaSビジネス', ko: 'SaaS 비즈니스', vi: 'Kinh doanh SaaS', th: 'ธุรกิจ SaaS', fa: 'کسب‌وکار SaaS' },
    'Plans & Packages': { bn: 'প্ল্যান ও প্যাকেজ', hi: 'प्लान और पैकेज', ar: 'الخطط والباقات', ur: 'پلانز اور پیکجز', id: 'Paket & Rencana', es: 'Planes y Paquetes', fr: 'Plans & Forfaits', de: 'Tarife & Pakete', tr: 'Planlar ve Paketler', ru: 'Тарифы и пакеты', zh: '套餐与方案', pt: 'Planos e Pacotes', ja: 'プランとパッケージ', ko: '요금제 및 패키지', vi: 'Gói & Kế hoạch', th: 'แพ็กเกจ', fa: 'طرح‌ها و بسته‌ها' },
    'Clients & Bots': { bn: 'ক্লায়েন্ট ও বট', hi: 'क्लाइंट और बॉट्स', ar: 'العملاء والبوتات', ur: 'کلائنٹس اور بوٹس', id: 'Klien & Bot', es: 'Clientes y Bots', fr: 'Clients & Bots', de: 'Kunden & Bots', tr: 'Müşteriler ve Botlar', ru: 'Клиенты и боты', zh: '客户与机器人', pt: 'Clientes e Bots', ja: 'クライアントとボット', ko: '고객 및 봇', vi: 'Khách hàng & Bot', th: 'ลูกค้าและบอท', fa: 'مشتریان و ربات‌ها' },
    'Revenue & Billing': { bn: 'আয় ও বিলিং', hi: 'राजस्व और बिलिंग', ar: 'الإيرادات والفواتير', ur: 'آمدنی اور بلنگ', id: 'Pendapatan & Tagihan', es: 'Ingresos y Facturación', fr: 'Revenus & Facturation', de: 'Umsatz & Abrechnung', tr: 'Gelir ve Faturalandırma', ru: 'Доходы и счета', zh: '收入与账单', pt: 'Receita e Cobrança', ja: '収益と請求', ko: '수익 및 결제', vi: 'Doanh thu & Thanh toán', th: 'รายได้และการเรียกเก็บเงิน', fa: 'درآمد و صورت‌حساب' },
    'Infrastructure': { bn: 'ইনফ্রাস্ট্রাকচার', hi: 'इन्फ्रास्ट्रक्चर', ar: 'البنية التحتية', ur: 'انفراسٹرکچر', id: 'Infrastruktur', es: 'Infraestructura', fr: 'Infrastructure', de: 'Infrastruktur', tr: 'Altyapı', ru: 'Инфраструктура', zh: '基础设施', pt: 'Infraestrutura', ja: 'インフラ', ko: '인프라', vi: 'Hạ tầng', th: 'โครงสร้างพื้นฐาน', fa: 'زیرساخت' },
    'VPS Nodes': { bn: 'VPS নোডস', hi: 'VPS नोड्स', ar: 'عقد VPS', ur: 'VPS نوڈز', id: 'Node VPS', es: 'Nodos VPS', fr: 'Nœuds VPS', de: 'VPS-Knoten', tr: 'VPS Düğümleri', ru: 'VPS-узлы', zh: 'VPS 节点', pt: 'Nós VPS', ja: 'VPSノード', ko: 'VPS 노드', vi: 'Nút VPS', th: 'โหนด VPS', fa: 'نودهای VPS' },
    'Server Alerts': { bn: 'সার্ভার অ্যালার্ট', hi: 'सर्वर अलर्ट', ar: 'تنبيهات الخادم', ur: 'سرور الرٹس', id: 'Peringatan Server', es: 'Alertas del Servidor', fr: 'Alertes Serveur', de: 'Server-Warnungen', tr: 'Sunucu Uyarıları', ru: 'Оповещения сервера', zh: '服务器告警', pt: 'Alertas do Servidor', ja: 'サーバーアラート', ko: '서버 알림', vi: 'Cảnh báo máy chủ', th: 'การแจ้งเตือนเซิร์ฟเวอร์', fa: 'هشدارهای سرور' },
    'Tools & System': { bn: 'টুলস ও সিস্টেম', hi: 'टूल्स और सिस्टम', ar: 'الأدوات والنظام', ur: 'ٹولز اور سسٹم', id: 'Alat & Sistem', es: 'Herramientas y Sistema', fr: 'Outils & Système', de: 'Tools & System', tr: 'Araçlar ve Sistem', ru: 'Инструменты и система', zh: '工具与系统', pt: 'Ferramentas e Sistema', ja: 'ツールとシステム', ko: '도구 및 시스템', vi: 'Công cụ & Hệ thống', th: 'เครื่องมือและระบบ', fa: 'ابزارها و سیستم' },
    'AI Plugin': { bn: 'AI প্লাগইন', hi: 'AI प्लगइन', ar: 'إضافة الذكاء الاصطناعي', ur: 'AI پلگ ان', id: 'Plugin AI', es: 'Plugin IA', fr: 'Plugin IA', de: 'KI-Plugin', tr: 'YZ Eklentisi', ru: 'ИИ-плагин', zh: 'AI 插件', pt: 'Plugin IA', ja: 'AIプラグイン', ko: 'AI 플러그인', vi: 'Plugin AI', th: 'ปลั๊กอิน AI', fa: 'افزونه هوش مصنوعی' },
    'Security Shield': { bn: 'সিকিউরিটি শিল্ড', hi: 'सुरक्षा शील्ड', ar: 'درع الأمان', ur: 'سیکیورٹی شیلڈ', id: 'Perisai Keamanan', es: 'Escudo de Seguridad', fr: 'Bouclier de Sécurité', de: 'Sicherheitsschild', tr: 'Güvenlik Kalkanı', ru: 'Щит безопасности', zh: '安全防护', pt: 'Escudo de Segurança', ja: 'セキュリティシールド', ko: '보안 쉴드', vi: 'Lá chắn bảo mật', th: 'เกราะความปลอดภัย', fa: 'سپر امنیتی' },
    'Support Inbox': { bn: 'সাপোর্ট ইনবক্স', hi: 'सहायता इनबॉक्स', ar: 'صندوق الدعم', ur: 'سپورٹ ان باکس', id: 'Kotak Masuk Dukungan', es: 'Buzón de Soporte', fr: 'Boîte Support', de: 'Support-Posteingang', tr: 'Destek Gelen Kutusu', ru: 'Входящие поддержки', zh: '客服收件箱', pt: 'Caixa de Suporte', ja: 'サポート受信箱', ko: '지원 받은편지함', vi: 'Hộp thư hỗ trợ', th: 'กล่องข้อความสนับสนุน', fa: 'صندوق پشتیبانی' },

    // Settings Tabs
    'General': { bn: 'সাধারণ', hi: 'सामान्य', ar: 'عام', ur: 'عمومی', id: 'Umum', es: 'General', fr: 'Général', de: 'Allgemein', tr: 'Genel', ru: 'Общие', zh: '常规', pt: 'Geral', ja: '一般', ko: '일반', vi: 'Chung', th: 'ทั่วไป', fa: 'عمومی' },
    'Payment Methods': { bn: 'পেমেন্ট মেথড', hi: 'भुगतान के तरीके', ar: 'طرق الدفع', ur: 'ادائیگی کے طریقے', id: 'Metode Pembayaran', es: 'Métodos de Pago', fr: 'Moyens de paiement', de: 'Zahlungsmethoden', tr: 'Ödeme Yöntemleri', ru: 'Способы оплаты', zh: '支付方式', pt: 'Métodos de Pagamento', ja: '支払い方法', ko: '결제 수단', vi: 'Phương thức thanh toán', th: 'วิธีการชำระเงิน', fa: 'روش‌های پرداخت' },

    // Login Page
    'Super Admin Panel': { bn: 'সুপার অ্যাডমিন প্যানেল', hi: 'सुपर एडमिन पैनल', ar: 'لوحة المشرف العام', ur: 'سپر ایڈمن پینل', id: 'Panel Super Admin', es: 'Panel Super Admin', fr: 'Panneau Super Admin', de: 'Super-Admin-Panel', tr: 'Süper Yönetici Paneli', ru: 'Панель суперадмина', zh: '超级管理面板', pt: 'Painel Super Admin', ja: 'スーパー管理パネル', ko: '슈퍼 관리자 패널', vi: 'Bảng siêu quản trị', th: 'แผงผู้ดูแลระดับสูง', fa: 'پنل مدیر کل' },
    'Shop Admin Panel': { bn: 'শপ অ্যাডমিন প্যানেল', hi: 'शॉप एडमिन पैनल', ar: 'لوحة إدارة المتجر', ur: 'شاپ ایڈمن پینل', id: 'Panel Admin Toko', es: 'Panel Admin Tienda', fr: 'Panneau Admin Boutique', de: 'Shop-Admin-Panel', tr: 'Mağaza Yönetim Paneli', ru: 'Панель магазина', zh: '商店管理面板', pt: 'Painel Admin da Loja', ja: 'ショップ管理パネル', ko: '스토어 관리자 패널', vi: 'Bảng quản trị cửa hàng', th: 'แผงผู้ดูแลร้าน', fa: 'پنل مدیریت فروشگاه' },
    'Enter your Super Admin token to sign in': { bn: 'সাইন ইন করতে আপনার সুপার অ্যাডমিন টোকেন দিন', hi: 'साइन इन करने के लिए अपना सुपर एडमिन टोकन दर्ज करें', ar: 'أدخل رمز المشرف العام لتسجيل الدخول', ur: 'سائن ان کرنے کے لیے اپنا سپر ایڈمن ٹوکن درج کریں', id: 'Masukkan token Super Admin Anda untuk masuk', es: 'Ingresa tu token de Super Admin para iniciar sesión', fr: 'Entrez votre jeton Super Admin pour vous connecter', de: 'Super-Admin-Token zur Anmeldung eingeben', tr: 'Giriş yapmak için Süper Yönetici anahtarınızı girin', ru: 'Введите токен суперадмина для входа', zh: '请输入您的超级管理员令牌登录', pt: 'Insira seu token de Super Admin para entrar', ja: 'ログインするにはスーパー管理者トークンを入力してください', ko: '로그인하려면 슈퍼 관리자 토큰을 입력하세요', vi: 'Nhập mã Super Admin để đăng nhập', th: 'กรอกโทเค็นผู้ดูแลระดับสูงเพื่อเข้าสู่ระบบ', fa: 'برای ورود توکن مدیر کل را وارد کنید' },
    'Enter your Admin token to sign in': { bn: 'সাইন ইন করতে আপনার অ্যাডমিন টোকেন দিন', hi: 'साइन इन करने के लिए अपना एडमिन टोकन दर्ज करें', ar: 'أدخل رمز المشرف لتسجيل الدخول', ur: 'سائن ان کرنے کے لیے اپنا ایڈمن ٹوکن درج کریں', id: 'Masukkan token Admin Anda untuk masuk', es: 'Ingresa tu token de Admin para iniciar sesión', fr: 'Entrez votre jeton Admin pour vous connecter', de: 'Admin-Token zur Anmeldung eingeben', tr: 'Giriş yapmak için Yönetici anahtarınızı girin', ru: 'Введите токен администратора', zh: '请输入管理员令牌登录', pt: 'Insira seu token Admin para entrar', ja: 'ログインするには管理者トークンを入力してください', ko: '로그인하려면 관리자 토큰을 입력하세요', vi: 'Nhập mã Admin để đăng nhập', th: 'กรอกโทเค็นผู้ดูแลเพื่อเข้าสู่ระบบ', fa: 'برای ورود توکن مدیر را وارد کنید' },
    'Enter your token to sign in': { bn: 'সাইন ইন করতে আপনার টোকেন দিন', hi: 'साइन इन करने के लिए अपना टोकन दर्ज करें', ar: 'أدخل الرمز الخاص بك لتسجيل الدخول', ur: 'سائن ان کرنے کے لیے اپنا ٹوکن درج کریں', id: 'Masukkan token Anda untuk masuk', es: 'Ingresa tu token para iniciar sesión', fr: 'Entrez votre jeton pour vous connecter', de: 'Token zur Anmeldung eingeben', tr: 'Giriş yapmak için anahtarınızı girin', ru: 'Введите токен для входа', zh: '请输入令牌登录', pt: 'Insira seu token para entrar', ja: 'ログインするにはトークンを入力してください', ko: '로그인하려면 토큰을 입력하세요', vi: 'Nhập mã của bạn để đăng nhập', th: 'กรอกโทเค็นเพื่อเข้าสู่ระบบ', fa: 'برای ورود توکن خود را وارد کنید' },
    'Super Admin Token': { bn: 'সুপার অ্যাডমিন টোকেন', hi: 'सुपर एडमिन टोकन', ar: 'رمز المشرف العام', ur: 'سپر ایڈمن ٹوکن', id: 'Token Super Admin', es: 'Token Super Admin', fr: 'Jeton Super Admin', de: 'Super-Admin-Token', tr: 'Süper Yönetici Anahtarı', ru: 'Токен суперадмина', zh: '超级管理员令牌', pt: 'Token Super Admin', ja: 'スーパー管理者トークン', ko: '슈퍼 관리자 토큰', vi: 'Mã Super Admin', th: 'โทเค็นผู้ดูแลระดับสูง', fa: 'توکن مدیر کل' },
    'Admin Token': { bn: 'অ্যাডমিন টোকেন', hi: 'एडमिन टोकन', ar: 'رمز المشرف', ur: 'ایڈمن ٹوکن', id: 'Token Admin', es: 'Token Admin', fr: 'Jeton Admin', de: 'Admin-Token', tr: 'Yönetici Anahtarı', ru: 'Токен администратора', zh: '管理员令牌', pt: 'Token Admin', ja: '管理者トークン', ko: '관리자 토큰', vi: 'Mã Admin', th: 'โทเค็นผู้ดูแล', fa: 'توکن مدیر' },
    'Enter your token…': { bn: 'আপনার টোকেন লিখুন…', hi: 'अपना टोकन दर्ज करें…', ar: 'أدخل الرمز…', ur: 'اپنا ٹوکن درج کریں…', id: 'Masukkan token…', es: 'Ingresa tu token…', fr: 'Entrez votre jeton…', de: 'Token eingeben…', tr: 'Anahtarınızı girin…', ru: 'Введите токен…', zh: '输入令牌…', pt: 'Digite seu token…', ja: 'トークンを入力…', ko: '토큰 입력…', vi: 'Nhập mã…', th: 'กรอกโทเค็น…', fa: 'توکن را وارد کنید…' },
    'Login to Dashboard': { bn: 'ড্যাশবোর্ডে লগইন করুন', hi: 'डैशबोर्ड में लॉगिन करें', ar: 'تسجيل الدخول للوحة التحكم', ur: 'ڈیش بورڈ میں لاگ ان کریں', id: 'Masuk ke Dasbor', es: 'Iniciar sesión', fr: 'Se connecter au tableau', de: 'Zum Dashboard anmelden', tr: 'Panele Giriş Yap', ru: 'Войти в панель', zh: '登录面板', pt: 'Entrar no Painel', ja: 'ダッシュボードにログイン', ko: '대시보드 로그인', vi: 'Đăng nhập bảng điều khiển', th: 'เข้าสู่แดชบอร์ด', fa: 'ورود به داشبورد' },

    // AI Assistant Panel
    'AI Assistant': { bn: 'AI সহকারী', hi: 'AI सहायक', ar: 'مساعد الذكاء الاصطناعي', ur: 'AI اسسٹنٹ', id: 'Asisten AI', es: 'Asistente IA', fr: 'Assistant IA', de: 'KI-Assistent', tr: 'YZ Asistanı', ru: 'ИИ-ассистент', zh: 'AI 助手', pt: 'Assistente IA', ja: 'AIアシスタント', ko: 'AI 어시스턴트', vi: 'Trợ lý AI', th: 'ผู้ช่วย AI', fa: 'دستیار هوش مصنوعی' },
    'Type a message or press 🎤…': { bn: 'মেসেজ লিখুন বা 🎤 চাপুন…', hi: 'संदेश लिखें या 🎤 दबाएं…', ar: 'اكتب رسالة أو اضغط 🎤…', ur: 'پیغام لکھیں یا 🎤 دبائیں…', id: 'Ketik pesan atau tekan 🎤…', es: 'Escribe un mensaje o pulsa 🎤…', fr: 'Écrivez un message ou appuyez sur 🎤…', de: 'Nachricht eingeben oder 🎤 drücken…', tr: 'Mesaj yazın veya 🎤 basın…', ru: 'Напишите сообщение или нажмите 🎤…', zh: '输入消息或按 🎤…', pt: 'Digite uma mensagem ou aperte 🎤…', ja: 'メッセージを入力または 🎤…', ko: '메시지를 입력하거나 🎤 누르세요…', vi: 'Nhập tin nhắn hoặc nhấn 🎤…', th: 'พิมพ์ข้อความหรือกด 🎤…', fa: 'پیام بنویسید یا 🎤 را بزنید…' },
    'AI Live Activity': { bn: 'AI লাইভ অ্যাক্টিভিটি', hi: 'AI लाइव गतिविधि', ar: 'نشاط الذكاء المباشر', ur: 'AI لائیو سرگرمی', id: 'Aktivitas Langsung AI', es: 'Actividad en Vivo IA', fr: 'Activité en Direct IA', de: 'KI-Live-Aktivität', tr: 'YZ Canlı Etkinlik', ru: 'Активность ИИ', zh: 'AI 实时动态', pt: 'Atividade ao Vivo IA', ja: 'AIライブ履歴', ko: 'AI 실시간 활동', vi: 'Hoạt động trực tiếp AI', th: 'กิจกรรมสดของ AI', fa: 'فعالیت زنده هوش مصنوعی' },
    'Speak or type here in Live Mode…': { bn: 'লাইভ মোডে বলুন বা এখানে লিখুন…', hi: 'लाइव मोड में बोलें या लिखें…', ar: 'تحدث أو اكتب في الوضع المباشر…', ur: 'لائیو موڈ میں بولیں یا لکھیں…', id: 'Bicara atau ketik di Mode Langsung…', es: 'Habla o escribe en Modo Vivo…', fr: 'Parlez ou écrivez en Mode Direct…', de: 'Im Live-Modus sprechen oder tippen…', tr: 'Canlı Modda konuşun veya yazın…', ru: 'Говорите или пишите в живом режиме…', zh: '在实时模式说话或输入…', pt: 'Fale ou digite no Modo Ao Vivo…', ja: 'ライブモードで話すか入力…', ko: '라이브 모드에서 말하거나 입력…', vi: 'Nói hoặc nhập trong Chế độ Trực tiếp…', th: 'พูดหรือพิมพ์ในโหมดสด…', fa: 'در حالت زنده صحبت کنید یا بنویسید…' },
    '✓ Yes, Confirm': { bn: '✓ হ্যাঁ, কনফার্ম করো', hi: '✓ हाँ, पुष्टि करें', ar: '✓ نعم، تأكيد', ur: '✓ جی ہاں، تصدیق کریں', id: '✓ Ya, Konfirmasi', es: '✓ Sí, Confirmar', fr: '✓ Oui, Confirmer', de: '✓ Ja, Bestätigen', tr: '✓ Evet, Onayla', ru: '✓ Да, подтвердить', zh: '✓ 是的，确认', pt: '✓ Sim, Confirmar', ja: '✓ はい、確定', ko: '✓ 예, 확인', vi: '✓ Có, Xác nhận', th: '✓ ใช่ ยืนยัน', fa: '✓ بله، تایید' },
    '✕ Cancel': { bn: '✕ বাতিল', hi: '✕ रद्द करें', ar: '✕ إلغاء', ur: '✕ منسوخ', id: '✕ Batal', es: '✕ Cancelar', fr: '✕ Annuler', de: '✕ Abbrechen', tr: '✕ İptal', ru: '✕ Отмена', zh: '✕ 取消', pt: '✕ Cancelar', ja: '✕ キャンセル', ko: '✕ 취소', vi: '✕ Hủy', th: '✕ ยกเลิก', fa: '✕ لغو' },
    'Auto-failover to next free AI': { bn: 'সমস্যা হলে পরের ফ্রি AI-তে অটো সুইচ', hi: 'सीमा पूरी होने पर अगले मुफ़्त AI पर स्विच', ar: 'تبديل تلقائي للذكاء المجاني التالي', ur: 'اگلے مفت AI پر خودکار منتقلی', id: 'Pindah otomatis ke AI gratis lain', es: 'Cambio automático a otra IA gratis', fr: 'Bascule auto vers autre IA gratuite', de: 'Auto-Wechsel zur nächsten freien KI', tr: 'Sonraki ücretsiz YZ otomatik geçiş', ru: 'Автопереключение на другой ИИ', zh: '自动切换至下一个免费 AI', pt: 'Alternar automaticamente para outra IA', ja: '次の無料AIへ自動切替', ko: '다음 무료 AI로 자동 전환', vi: 'Tự động chuyển sang AI miễn phí khác', th: 'สลับไปยัง AI ฟรีถัดไปอัตโนมัติ', fa: 'جابه جایی خودکار به هوش مصنوعی رایگان بعدی' },
    'Live AI Activity & Navigation Monitor': { bn: 'লাইভ AI অ্যাক্টিভিটি ও নেভিগেশন মনিটর', hi: 'लाइव AI गतिविधि और नेविगेशन मॉनिटर', ar: 'مراقبة نشاط الذكاء والتنقل المباشر', ur: 'لائیو AI سرگرمی اور نیویگیشن مانیٹر', id: 'Monitor Aktivitas & Navigasi AI', es: 'Monitor de Actividad y Navegación IA', fr: 'Moniteur d’Activité et Navigation IA', de: 'KI-Live-Aktivitäts- & Navigationsmonitor', tr: 'Canlı YZ Etkinlik ve Gezinme İzleyici', ru: 'Монитор активности и навигации ИИ', zh: '实时 AI 动态与导航监控', pt: 'Monitor de Atividade e Navegação IA', ja: 'AIライブ活動・ナビモニター', ko: 'AI 실시간 활동 및 탐색 모니터', vi: 'Theo dõi hoạt động & điều hướng AI', th: 'ตัวติดตามกิจกรรมและการนำทาง AI สด', fa: 'پایش زنده فعالیت و ناوبری هوش مصنوعی' },

    // Common Buttons & Actions
    'Save': { bn: 'সেভ করুন', hi: 'सहेजें', ar: 'حفظ', ur: 'محفوظ کریں', id: 'Simpan', es: 'Guardar', fr: 'Enregistrer', de: 'Speichern', tr: 'Kaydet', ru: 'Сохранить', zh: '保存', pt: 'Salvar', ja: '保存', ko: '저장', vi: 'Lưu', th: 'บันทึก', fa: 'ذخیره' },
    'Cancel': { bn: 'বাতিল', hi: 'रद्द करें', ar: 'إلغاء', ur: 'منسوخ کریں', id: 'Batal', es: 'Cancelar', fr: 'Annuler', de: 'Abbrechen', tr: 'İptal', ru: 'Отмена', zh: '取消', pt: 'Cancelar', ja: 'キャンセル', ko: '취소', vi: 'Hủy', th: 'ยกเลิก', fa: 'لغو' },
    'Delete': { bn: 'ডিলিট', hi: 'हटाएं', ar: 'حذف', ur: 'حذف کریں', id: 'Hapus', es: 'Eliminar', fr: 'Supprimer', de: 'Löschen', tr: 'Sil', ru: 'Удалить', zh: '删除', pt: 'Excluir', ja: '削除', ko: '삭제', vi: 'Xóa', th: 'ลบ', fa: 'حذف' },
    'Edit': { bn: 'এডিট', hi: 'संपादित करें', ar: 'تعديل', ur: 'ترمیم', id: 'Ubah', es: 'Editar', fr: 'Modifier', de: 'Bearbeiten', tr: 'Düzenle', ru: 'Изменить', zh: '编辑', pt: 'Editar', ja: '編集', ko: '수정', vi: 'Sửa', th: 'แก้ไข', fa: 'ویرایش' },
    'Add': { bn: 'যোগ করুন', hi: 'जोड़ें', ar: 'إضافة', ur: 'شامل کریں', id: 'Tambah', es: 'Añadir', fr: 'Ajouter', de: 'Hinzufügen', tr: 'Ekle', ru: 'Добавить', zh: '添加', pt: 'Adicionar', ja: '追加', ko: '추가', vi: 'Thêm', th: 'เพิ่ม', fa: 'افزودن' },
    'Refresh': { bn: 'রিফ্রেশ', hi: 'रीफ़्रेश', ar: 'تحديث', ur: 'ریفریش', id: 'Muat ulang', es: 'Actualizar', fr: 'Actualiser', de: 'Aktualisieren', tr: 'Yenile', ru: 'Обновить', zh: '刷新', pt: 'Atualizar', ja: '更新', ko: '새로고침', vi: 'Làm mới', th: 'รีเฟรช', fa: 'بازنشانی' },
    'Close': { bn: 'বন্ধ করুন', hi: 'बंद करें', ar: 'إغلاق', ur: 'بند کریں', id: 'Tutup', es: 'Cerrar', fr: 'Fermer', de: 'Schließen', tr: 'Kapat', ru: 'Закрыть', zh: '关闭', pt: 'Fechar', ja: '閉じる', ko: '닫기', vi: 'Đóng', th: 'ปิด', fa: 'بستن' },
    'Search': { bn: 'খুঁজুন', hi: 'खोजें', ar: 'بحث', ur: 'تلاش', id: 'Cari', es: 'Buscar', fr: 'Rechercher', de: 'Suchen', tr: 'Ara', ru: 'Поиск', zh: '搜索', pt: 'Buscar', ja: '検索', ko: '검색', vi: 'Tìm kiếm', th: 'ค้นหา', fa: 'جستجو' },
    'Loading…': { bn: 'লোড হচ্ছে…', hi: 'लोड हो रहा है…', ar: 'جارٍ التحميل…', ur: 'لوڈ ہو رہا ہے…', id: 'Memuat…', es: 'Cargando…', fr: 'Chargement…', de: 'Wird geladen…', tr: 'Yükleniyor…', ru: 'Загрузка…', zh: '加载中…', pt: 'Carregando…', ja: '読み込み中…', ko: '로딩 중…', vi: 'Đang tải…', th: 'กำลังโหลด…', fa: 'در حال بارگذاری…' },
    'Continue →': { bn: 'এগিয়ে যান →', hi: 'जारी रखें →', ar: 'متابعة ←', ur: 'جاری رکھیں ←', id: 'Lanjutkan →', es: 'Continuar →', fr: 'Continuer →', de: 'Weiter →', tr: 'Devam Et →', ru: 'Продолжить →', zh: '继续 →', pt: 'Continuar →', ja: '次へ →', ko: '계속 →', vi: 'Tiếp tục →', th: 'ดำเนินการต่อ →', fa: 'ادامه ←' },
    '← Back': { bn: '← ফিরে যান', hi: '← वापस', ar: 'رجوع →', ur: 'واپس →', id: '← Kembali', es: '← Volver', fr: '← Retour', de: '← Zurück', tr: '← Geri', ru: '← Назад', zh: '← 返回', pt: '← Voltar', ja: '← 戻る', ko: '← 뒤로', vi: '← Quay lại', th: '← กลับ', fa: 'بازگشت →' },
    'Done': { bn: 'সম্পন্ন', hi: 'हो गया', ar: 'تم', ur: 'مکمل', id: 'Selesai', es: 'Listo', fr: 'Terminé', de: 'Fertig', tr: 'Bitti', ru: 'Готово', zh: '完成', pt: 'Concluído', ja: '完了', ko: '완료', vi: 'Xong', th: 'เสร็จสิ้น', fa: 'انجام شد' },

    // Mini App Storefront
    'WELCOME BACK,': { bn: 'স্বাগতম,', hi: 'वापसी पर स्वागत है,', ar: 'مرحبًا بعودتك،', ur: 'خوش آمدید،', id: 'SELAMAT DATANG KEMBALI,', es: 'BIENVENIDO DE NUEVO,', fr: 'BON RETOUR,', de: 'WILLKOMMEN ZURÜCK,', tr: 'TEKRAR HOŞ GELDİNİZ,', ru: 'С ВОЗВРАЩЕНИЕМ,', zh: '欢迎回来，', pt: 'BEM-VINDO DE VOLTA,', ja: 'おかえりなさい、', ko: '다시 오신 것을 환영합니다,', vi: 'CHÀO MỪNG TRỞ LẠI,', th: 'ยินดีต้อนรับกลับ,', fa: 'خوش آمدید،' },
    'Balance': { bn: 'ব্যালেন্স', hi: 'बैलेंस', ar: 'الرصيد', ur: 'بیلنس', id: 'Saldo', es: 'Saldo', fr: 'Solde', de: 'Guthaben', tr: 'Bakiye', ru: 'Баланс', zh: '余额', pt: 'Saldo', ja: '残高', ko: '잔액', vi: 'Số dư', th: 'ยอดเงิน', fa: 'موجودی' },
    'BALANCE': { bn: 'ব্যালেন্স', hi: 'बैलेंस', ar: 'الرصيد', ur: 'بیلنس', id: 'SALDO', es: 'SALDO', fr: 'SOLDE', de: 'GUTHABEN', tr: 'BAKİYE', ru: 'БАЛАНС', zh: '余额', pt: 'SALDO', ja: '残高', ko: '잔액', vi: 'SỐ DƯ', th: 'ยอดเงิน', fa: 'موجودی' },
    'TOKENS': { bn: 'টোকেন', hi: 'टोकन', ar: 'الرموز', ur: 'ٹوکنز', id: 'TOKEN', es: 'TOKENS', fr: 'JETONS', de: 'TOKENS', tr: 'JETON', ru: 'ТОКЕНЫ', zh: '代币', pt: 'TOKENS', ja: 'トークン', ko: '토큰', vi: 'TOKEN', th: 'โทเค็น', fa: 'توکن' },
    'GEMS': { bn: 'জেমস', hi: 'जेम्स', ar: 'الجواهر', ur: 'جیمز', id: 'PERMATA', es: 'GEMAS', fr: 'GEMMES', de: 'JUWELEN', tr: 'ELMAS', ru: 'КРИСТАЛЛЫ', zh: '宝石', pt: 'GEMAS', ja: 'ジェム', ko: '젬', vi: 'ĐÁ QUÝ', th: 'เพชร', fa: 'الماس' },
    'TOKENS (TC)': { bn: 'টোকেন (TC)', hi: 'टोकन (TC)', ar: 'الرموز (TC)', ur: 'ٹوکنز (TC)', id: 'TOKEN (TC)', es: 'TOKENS (TC)', fr: 'JETONS (TC)', de: 'TOKENS (TC)', tr: 'JETON (TC)', ru: 'ТОКЕНЫ (TC)', zh: '代币 (TC)', pt: 'TOKENS (TC)', ja: 'トークン (TC)', ko: '토큰 (TC)', vi: 'TOKEN (TC)', th: 'โทเค็น (TC)', fa: 'توکن (TC)' },
    'GEMS (JS)': { bn: 'জেমস (JS)', hi: 'जेम्स (JS)', ar: 'الجواهر (JS)', ur: 'جیمز (JS)', id: 'PERMATA (JS)', es: 'GEMAS (JS)', fr: 'GEMMES (JS)', de: 'JUWELEN (JS)', tr: 'ELMAS (JS)', ru: 'КРИСТАЛЛЫ (JS)', zh: '宝石 (JS)', pt: 'GEMAS (JS)', ja: 'ジェム (JS)', ko: '젬 (JS)', vi: 'ĐÁ QUÝ (JS)', th: 'เพชร (JS)', fa: 'الماس (JS)' },
    'TOTAL ASSETS': { bn: 'মোট সম্পদ', hi: 'कुल संपत्ति', ar: 'إجمالي الأصول', ur: 'کل اثاثے', id: 'TOTAL ASET', es: 'ACTIVOS TOTALES', fr: 'ACTIFS TOTAUX', de: 'GESAMTVERMÖGEN', tr: 'TOPLAM VARLIK', ru: 'ВСЕГО АКТИВОВ', zh: '总资产', pt: 'ATIVOS TOTAIS', ja: '総資産', ko: '총 자산', vi: 'TỔNG TÀI SẢN', th: 'สินทรัพย์ทั้งหมด', fa: 'کل دارایی' },
    'ESTIMATED VALUE': { bn: 'আনুমানিক মূল্য', hi: 'अनुमानित मूल्य', ar: 'القيمة التقديرية', ur: 'تخمینی قدر', id: 'PERKIRAAN NILAI', es: 'VALOR ESTIMADO', fr: 'VALEUR ESTIMÉE', de: 'GESCHÄTZTER WERT', tr: 'TAHMİNİ DEĞER', ru: 'ОЦЕНОЧНАЯ СТОИМОСТЬ', zh: '估值', pt: 'VALOR ESTIMADO', ja: '推定価値', ko: '예상 가치', vi: 'GIÁ TRỊ ƯỚC TÍNH', th: 'มูลค่าโดยประมาณ', fa: 'ارزش تخمینی' },
    'Spent': { bn: 'খরচ', hi: 'खर्च', ar: 'المصروف', ur: 'خرچ', id: 'Terpakai', es: 'Gastado', fr: 'Dépensé', de: 'Ausgegeben', tr: 'Harcanan', ru: 'Потрачено', zh: '已消费', pt: 'Gasto', ja: '利用額', ko: '사용 금액', vi: 'Đã chi', th: 'ใช้จ่ายแล้ว', fa: 'هزینه‌شده' },
    'Shop': { bn: 'শপ', hi: 'शॉप', ar: 'المتجر', ur: 'شاپ', id: 'Toko', es: 'Tienda', fr: 'Boutique', de: 'Shop', tr: 'Mağaza', ru: 'Магазин', zh: '商城', pt: 'Loja', ja: 'ショップ', ko: '쇼핑', vi: 'Mua sắm', th: 'ร้านค้า', fa: 'فروشگاه' },
    'Deposit': { bn: 'ডিপোজিট', hi: 'जमा करें', ar: 'إيداع', ur: 'ڈپازٹ', id: 'Deposit', es: 'Depositar', fr: 'Déposer', de: 'Einzahlen', tr: 'Yatır', ru: 'Пополнить', zh: '充值', pt: 'Depositar', ja: '入金', ko: '충전', vi: 'Nạp tiền', th: 'ฝากเงิน', fa: 'واریز' },
    'Transfer': { bn: 'ট্রান্সফার', hi: 'ट्रांसफर', ar: 'تحويل', ur: 'منتقلی', id: 'Transfer', es: 'Transferir', fr: 'Transférer', de: 'Überweisen', tr: 'Transfer', ru: 'Перевод', zh: '转账', pt: 'Transferir', ja: '送金', ko: '송금', vi: 'Chuyển tiền', th: 'โอนเงิน', fa: 'انتقال' },
    'Transfer Assets': { bn: 'ব্যালেন্স ট্রান্সফার', hi: 'संपत्ति ट्रांसफर', ar: 'تحويل الأصول', ur: 'اثاثہ منتقل کریں', id: 'Transfer Aset', es: 'Transferir Activos', fr: 'Transférer des actifs', de: 'Guthaben senden', tr: 'Varlık Transferi', ru: 'Перевод средств', zh: '资产转账', pt: 'Transferir Ativos', ja: '資産を送金', ko: '자산 전송', vi: 'Chuyển tài sản', th: 'โอนสินทรัพย์', fa: 'انتقال دارایی' },
    'Business': { bn: 'বিজনেস (হোলসেল)', hi: 'बिज़नेस', ar: 'الأعمال', ur: 'بزنس', id: 'Bisnis', es: 'Negocios', fr: 'Entreprise', de: 'Business', tr: 'İşletme', ru: 'Бизнес', zh: '批发业务', pt: 'Negócios', ja: 'ビジネス', ko: '비즈니스', vi: 'Kinh doanh', th: 'ธุรกิจ', fa: 'کسب‌وکار' },
    'Redeem Tokens': { bn: 'টোকেন রিডিম', hi: 'टोकन रिडीम करें', ar: 'استرداد الرموز', ur: 'ٹوکن ریڈیم کریں', id: 'Tukar Token', es: 'Canjear Tokens', fr: 'Échanger des jetons', de: 'Tokens einlösen', tr: 'Jeton Kullan', ru: 'Активировать код', zh: '兑换代币', pt: 'Resgatar Tokens', ja: 'トークン引換', ko: '토큰 교환', vi: 'Đổi Token', th: 'แลกโทเค็น', fa: 'دریافت توکن' },
    'Redeem Code': { bn: 'রিডিম কোড', hi: 'रिडीम कोड', ar: 'استرداد الرمز', ur: 'ریڈیم کوڈ', id: 'Tukar Kode', es: 'Canjear Código', fr: 'Utiliser un code', de: 'Code einlösen', tr: 'Kod Kullan', ru: 'Промокод', zh: '兑换码', pt: 'Resgatar Código', ja: 'コード引換', ko: '코드 교환', vi: 'Nhập mã đổi', th: 'แลกโค้ด', fa: 'کد هدیه' },
    'Leaderboard': { bn: 'লিডারবোর্ড', hi: 'लीडरबोर्ड', ar: 'لوحة المتصدرين', ur: 'لیڈر بورڈ', id: 'Papan Peringkat', es: 'Clasificación', fr: 'Classement', de: 'Bestenliste', tr: 'Lider Tablosu', ru: 'Лидеры', zh: '排行榜', pt: 'Classificação', ja: 'ランキング', ko: '리더보드', vi: 'Bảng xếp hạng', th: 'กระดานผู้นำ', fa: 'برترین‌ها' },
    'Invite & Earn': { bn: 'আমন্ত্রণ ও আয়', hi: 'आमंत्रित करें और कमाएं', ar: 'ادعُ واكسب', ur: 'دعوت دیں اور کمائیں', id: 'Undang & Hasilkan', es: 'Invita y Gana', fr: 'Inviter & Gagner', de: 'Einladen & Verdienen', tr: 'Davet Et ve Kazan', ru: 'Пригласить и заработать', zh: '邀请赚钱', pt: 'Convide e Ganhe', ja: '招待して稼ぐ', ko: '초대하고 적립', vi: 'Mời & Nhận thưởng', th: 'เชิญและรับรายได้', fa: 'دعوت و کسب درآمد' },
    'Language': { bn: 'ভাষা', hi: 'भाषा', ar: 'اللغة', ur: 'زبان', id: 'Bahasa', es: 'Idioma', fr: 'Langue', de: 'Sprache', tr: 'Dil', ru: 'Язык', zh: '语言', pt: 'Idioma', ja: '言語', ko: '언어', vi: 'Ngôn ngữ', th: 'ภาษา', fa: 'زبان' },
    'Notifications': { bn: 'নোটিফিকেশন', hi: 'सूचनाएं', ar: 'الإشعارات', ur: 'اطلاعات', id: 'Notifikasi', es: 'Notificaciones', fr: 'Notifications', de: 'Benachrichtigungen', tr: 'Bildirimler', ru: 'Уведомления', zh: '通知', pt: 'Notificações', ja: '通知', ko: '알림', vi: 'Thông báo', th: 'การแจ้งเตือน', fa: 'اعلان‌ها' },
    'API Management': { bn: 'API ম্যানেজমেন্ট', hi: 'API प्रबंधन', ar: 'إدارة API', ur: 'API مینجمنٹ', id: 'Manajemen API', es: 'Gestión de API', fr: 'Gestion API', de: 'API-Verwaltung', tr: 'API Yönetimi', ru: 'Управление API', zh: 'API 管理', pt: 'Gestão de API', ja: 'API管理', ko: 'API 관리', vi: 'Quản lý API', th: 'จัดการ API', fa: 'مدیریت API' },
    'Appearance': { bn: 'অ্যাপিয়ারেন্স', hi: 'दिखावट', ar: 'المظهر', ur: 'ظاہری شکل', id: 'Tampilan', es: 'Apariencia', fr: 'Apparence', de: 'Erscheinungsbild', tr: 'Görünüm', ru: 'Внешний вид', zh: '外观', pt: 'Aparência', ja: '外観', ko: '테마', vi: 'Giao diện', th: 'รูปลักษณ์', fa: 'ظاهر' },
    'Recent Activity': { bn: 'সাম্প্রতিক কার্যক্রম', hi: 'हाल की गतिविधि', ar: 'النشاط الأخير', ur: 'حالیہ سرگرمی', id: 'Aktivitas Terbaru', es: 'Actividad Reciente', fr: 'Activité récente', de: 'Letzte Aktivität', tr: 'Son Etkinlikler', ru: 'Недавняя активность', zh: '最近动态', pt: 'Atividade Recente', ja: '最近のアクティビティ', ko: '최근 활동', vi: 'Hoạt động gần đây', th: 'กิจกรรมล่าสุด', fa: 'فعالیت اخیر' },
    'SEE ALL': { bn: 'সব দেখুন', hi: 'सभी देखें', ar: 'عرض الكل', ur: 'سب دیکھیں', id: 'LIHAT SEMUA', es: 'VER TODO', fr: 'VOIR TOUT', de: 'ALLE ANSEHEN', tr: 'TÜMÜNÜ GÖR', ru: 'ВСЕ', zh: '查看全部', pt: 'VER TUDO', ja: 'すべて見る', ko: '모두 보기', vi: 'XEM TẤT CẢ', th: 'ดูทั้งหมด', fa: 'مشاهده همه' },
    'Profile': { bn: 'প্রোফাইল', hi: 'प्रोफ़ाइल', ar: 'الملف الشخصي', ur: 'پروفائل', id: 'Profil', es: 'Perfil', fr: 'Profil', de: 'Profil', tr: 'Profil', ru: 'Профиль', zh: '个人中心', pt: 'Perfil', ja: 'プロフィール', ko: '프로필', vi: 'Hồ sơ', th: 'โปรไฟล์', fa: 'پروفایل' },
    'HOME': { bn: 'হোম', hi: 'होम', ar: 'الرئيسية', ur: 'ہوم', id: 'BERANDA', es: 'INICIO', fr: 'ACCUEIL', de: 'START', tr: 'ANA SAYFA', ru: 'ГЛАВНАЯ', zh: '首页', pt: 'INÍCIO', ja: 'ホーム', ko: '홈', vi: 'TRANG CHỦ', th: 'หน้าหลัก', fa: 'خانه' },
    'ORDERS': { bn: 'অর্ডার', hi: 'ऑर्डर', ar: 'الطلبات', ur: 'آرڈرز', id: 'PESANAN', es: 'PEDIDOS', fr: 'COMMANDES', de: 'BESTELLUNGEN', tr: 'SİPARİŞLER', ru: 'ЗАКАЗЫ', zh: '订单', pt: 'PEDIDOS', ja: '注文', ko: '주문', vi: 'ĐƠN HÀNG', th: 'คำสั่งซื้อ', fa: 'سفارش‌ها' },
    'INVITE': { bn: 'আমন্ত্রণ', hi: 'आमंत्रित', ar: 'دعوة', ur: 'دعوت', id: 'UNDANG', es: 'INVITAR', fr: 'INVITER', de: 'EINLADEN', tr: 'DAVET', ru: 'ПРИГЛАСИТЬ', zh: '邀请', pt: 'CONVIDAR', ja: '招待', ko: '초대', vi: 'MỜI', th: 'เชิญ', fa: 'دعوت' },
    'PROFILE': { bn: 'প্রোফাইল', hi: 'प्रोफ़ाइल', ar: 'الملف', ur: 'پروفائل', id: 'PROFIL', es: 'PERFIL', fr: 'PROFIL', de: 'PROFIL', tr: 'PROFİL', ru: 'ПРОФИЛЬ', zh: '我的', pt: 'PERFIL', ja: 'マイページ', ko: '프로필', vi: 'HỒ SƠ', th: 'โปรไฟล์', fa: 'پروفایل' },
    'DISPLAY & SECURITY': { bn: 'ডিসপ্লে ও নিরাপত্তা', hi: 'डिस्प्ले और सुरक्षा', ar: 'العرض والأمان', ur: 'ڈسپلے اور سیکیورٹی', id: 'TAMPILAN & KEAMANAN', es: 'PANTALLA Y SEGURIDAD', fr: 'AFFICHAGE & SÉCURITÉ', de: 'ANZEIGE & SICHERHEIT', tr: 'GÖRÜNÜM VE GÜVENLİK', ru: 'ЭКРАН И БЕЗОПАСНОСТЬ', zh: '显示与安全', pt: 'TELA E SEGURANÇA', ja: '表示とセキュリティ', ko: '화면 및 보안', vi: 'HIỂN THỊ & BẢO MẬT', th: 'การแสดงผลและความปลอดภัย', fa: 'نمایش و امنیت' },
    'RECENT ACTIVITY': { bn: 'সাম্প্রতিক কার্যক্রম', hi: 'हाल की गतिविधि', ar: 'النشاط الأخير', ur: 'حالیہ سرگرمی', id: 'AKTIVITAS TERBARU', es: 'ACTIVIDAD RECIENTE', fr: 'ACTIVITÉ RÉCENTE', de: 'LETZTE AKTIVITÄT', tr: 'SON ETKİNLİKLER', ru: 'НЕДАВНЯЯ АКТИВНОСТЬ', zh: '最近动态', pt: 'ATIVIDADE RECENTE', ja: '最近のアクティビティ', ko: '최근 활동', vi: 'HOẠT ĐỘNG GẦN ĐÂY', th: 'กิจกรรมล่าสุด', fa: 'فعالیت‌های اخیر' },
    'MY ORDERS': { bn: 'আমার অর্ডার', hi: 'मेरे ऑर्डर', ar: 'طلباتي', ur: 'میرے آرڈرز', id: 'PESANAN SAYA', es: 'MIS PEDIDOS', fr: 'MES COMMANDES', de: 'MEINE BESTELLUNGEN', tr: 'SİPARİŞLERİM', ru: 'МОИ ЗАКАЗЫ', zh: '我的订单', pt: 'MEUS PEDIDOS', ja: '注文履歴', ko: '내 주문', vi: 'ĐƠN HÀNG CỦA TÔI', th: 'คำสั่งซื้อของฉัน', fa: 'سفارش‌های من' },
    'CHOOSE PAYMENT METHOD': { bn: 'পেমেন্ট মাধ্যম বেছে নিন', hi: 'भुगतान विधि चुनें', ar: 'اختر طريقة الدفع', ur: 'ادائیگی کا طریقہ منتخب کریں', id: 'PILIH METODE PEMBAYARAN', es: 'ELIGE MÉTODO DE PAGO', fr: 'CHOISIR LE PAIEMENT', de: 'ZAHLUNGSMETHODE WÄHLEN', tr: 'ÖDEME YÖNTEMİ SEÇİN', ru: 'ВЫБЕРИТЕ СПОСОБ ОПЛАТЫ', zh: '选择支付方式', pt: 'ESCOLHA O PAGAMENTO', ja: '支払い方法を選択', ko: '결제 수단 선택', vi: 'CHỌN PHƯƠNG THỨC THANH TOÁN', th: 'เลือกวิธีชำระเงิน', fa: 'انتخاب روش پرداخت' },
    'DEPOSIT HISTORY': { bn: 'ডিপোজিট ইতিহাস', hi: 'जमा इतिहास', ar: 'سجل الإيداعات', ur: 'ڈپازٹ ہسٹری', id: 'RIWAYAT DEPOSIT', es: 'HISTORIAL DE DEPÓSITOS', fr: 'HISTORIQUE DES DÉPÔTS', de: 'EINZAHLUNGSVERLAUF', tr: 'YATIRIM GEÇMİŞİ', ru: 'ИСТОРИЯ ПОПОЛНЕНИЙ', zh: '充值记录', pt: 'HISTÓRICO DE DEPÓSITOS', ja: '入金履歴', ko: '충전 내역', vi: 'LỊCH SỬ NẠP TIỀN', th: 'ประวัติการฝาก', fa: 'تاریخچه واریز' },
    'Available Balance': { bn: 'উপলব্ধ ব্যালেন্স', hi: 'उपलब्ध शेष', ar: 'الرصيد المتاح', ur: 'دستیاب بیلنس', id: 'Saldo Tersedia', es: 'Saldo Disponible', fr: 'Solde Disponible', de: 'Verfügbares Guthaben', tr: 'Kullanılabilir Bakiye', ru: 'Доступный баланс', zh: '可用余额', pt: 'Saldo Disponível', ja: '利用可能残高', ko: '사용 가능 잔액', vi: 'Số dư khả dụng', th: 'ยอดเงินที่ใช้ได้', fa: 'موجودی قابل استفاده' },
    '🔍 Search products…': { bn: '🔍 প্রোডাক্ট খুঁজুন…', hi: '🔍 उत्पाद खोजें…', ar: '🔍 ابحث عن المنتجات…', ur: '🔍 مصنوعات تلاش کریں…', id: '🔍 Cari produk…', es: '🔍 Buscar productos…', fr: '🔍 Rechercher des produits…', de: '🔍 Produkte suchen…', tr: '🔍 Ürün ara…', ru: '🔍 Поиск товаров…', zh: '🔍 搜索商品…', pt: '🔍 Buscar produtos…', ja: '🔍 商品を検索…', ko: '🔍 상품 검색…', vi: '🔍 Tìm sản phẩm…', th: '🔍 ค้นหาสินค้า…', fa: '🔍 جستجوی محصولات…' },
    'History': { bn: 'ইতিহাস', hi: 'इतिहास', ar: 'السجل', ur: 'ہسٹری', id: 'Riwayat', es: 'Historial', fr: 'Historique', de: 'Verlauf', tr: 'Geçmiş', ru: 'История', zh: '历史记录', pt: 'Histórico', ja: '履歴', ko: '내역', vi: 'Lịch sử', th: 'ประวัติ', fa: 'تاریخچه' },
    'Support Team': { bn: 'সাপোর্ট টিম', hi: 'सहायता टीम', ar: 'فريق الدعم', ur: 'سپورٹ ٹیم', id: 'Tim Dukungan', es: 'Equipo de Soporte', fr: 'Équipe Support', de: 'Support-Team', tr: 'Destek Ekibi', ru: 'Служба поддержки', zh: '客服团队', pt: 'Equipe de Suporte', ja: 'サポートチーム', ko: '지원팀', vi: 'Đội ngũ hỗ trợ', th: 'ทีมสนับสนุน', fa: 'تیم پشتیبانی' },
    'Price': { bn: 'মূল্য', hi: 'कीमत', ar: 'السعر', ur: 'قیمت', id: 'Harga', es: 'Precio', fr: 'Prix', de: 'Preis', tr: 'Fiyat', ru: 'Цена', zh: '价格', pt: 'Preço', ja: '価格', ko: '가격', vi: 'Giá', th: 'ราคา', fa: 'قیمت' },
    'Quantity': { bn: 'পরিমাণ', hi: 'मात्रा', ar: 'الكمية', ur: 'مقدار', id: 'Jumlah', es: 'Cantidad', fr: 'Quantité', de: 'Menge', tr: 'Miktar', ru: 'Количество', zh: '数量', pt: 'Quantidade', ja: '数量', ko: '수량', vi: 'Số lượng', th: 'จำนวน', fa: 'تعداد' },
    'Total': { bn: 'মোট', hi: 'कुल', ar: 'الإجمالي', ur: 'کل', id: 'Total', es: 'Total', fr: 'Total', de: 'Gesamt', tr: 'Toplam', ru: 'Итого', zh: '总计', pt: 'Total', ja: '合計', ko: '합계', vi: 'Tổng cộng', th: 'รวม', fa: 'مجموع' },
    'Total Payable': { bn: 'সর্বমোট মূল্য', hi: 'कुल देय', ar: 'المبلغ المستحق', ur: 'کل قابل ادائیگی', id: 'Total Bayar', es: 'Total a Pagar', fr: 'Total à payer', de: 'Gesamtbetrag', tr: 'Ödenecek Tutar', ru: 'К оплате', zh: '应付总额', pt: 'Total a Pagar', ja: 'お支払い合計', ko: '총 결제 금액', vi: 'Tổng thanh toán', th: 'ยอดชำระทั้งหมด', fa: 'مبلغ قابل پرداخت' },
    '🔒 Confirm Order': { bn: '🔒 অর্ডার নিশ্চিত করুন', hi: '🔒 ऑर्डर की पुष्टि करें', ar: '🔒 تأكيد الطلب', ur: '🔒 آرڈر کی تصدیق کریں', id: '🔒 Konfirmasi Pesanan', es: '🔒 Confirmar Pedido', fr: '🔒 Confirmer la commande', de: '🔒 Bestellung bestätigen', tr: '🔒 Siparişi Onayla', ru: '🔒 Подтвердить заказ', zh: '🔒 确认下单', pt: '🔒 Confirmar Pedido', ja: '🔒 注文を確定', ko: '🔒 주문 확인', vi: '🔒 Xác nhận đơn hàng', th: '🔒 ยืนยันคำสั่งซื้อ', fa: '🔒 تایید سفارش' },
    'Order Delivered!': { bn: 'অর্ডার ডেলিভারি সম্পন্ন!', hi: 'ऑर्डर डिलीवर हो गया!', ar: 'تم تسليم الطلب!', ur: 'آرڈر فراہم کر دیا گیا!', id: 'Pesanan Terkirim!', es: '¡Pedido Entregado!', fr: 'Commande livrée !', de: 'Bestellung geliefert!', tr: 'Sipariş Teslim Edildi!', ru: 'Заказ доставлен!', zh: '订单已交付！', pt: 'Pedido Entregue!', ja: '注文が完了しました！', ko: '주문이 배송되었습니다!', vi: 'Đơn hàng đã giao!', th: 'ส่งมอบคำสั่งซื้อแล้ว!', fa: 'سفارش تحویل داده شد!' },
    '📋 Copy Credentials': { bn: '📋 তথ্য কপি করুন', hi: '📋 विवरण कॉपी करें', ar: '📋 نسخ البيانات', ur: '📋 تفصیلات کاپی کریں', id: '📋 Salin Kredensial', es: '📋 Copiar Credenciales', fr: '📋 Copier les identifiants', de: '📋 Zugangsdaten kopieren', tr: '📋 Bilgileri Kopyala', ru: '📋 Копировать данные', zh: '📋 复制卡密', pt: '📋 Copiar Credenciais', ja: '📋 認証情報をコピー', ko: '📋 정보 복사', vi: '📋 Sao chép thông tin', th: '📋 คัดลอกข้อมูล', fa: '📋 کپی اطلاعات' },
    '📤 Submit Deposit': { bn: '📤 ডিপোজিট জমা দিন', hi: '📤 जमा सबमिट करें', ar: '📤 إرسال الإيداع', ur: '📤 ڈپازٹ جمع کروائیں', id: '📤 Kirim Deposit', es: '📤 Enviar Depósito', fr: '📤 Envoyer le dépôt', de: '📤 Einzahlung senden', tr: '📤 Yatırımı Gönder', ru: '📤 Отправить заявку', zh: '📤 提交充值', pt: '📤 Enviar Depósito', ja: '📤 入金を送信', ko: '📤 충전 제출', vi: '📤 Gửi yêu cầu nạp', th: '📤 ส่งข้อมูลการฝาก', fa: '📤 ثبت واریز' },
    '↔️ Send Balance': { bn: '↔️ ব্যালেন্স পাঠান', hi: '↔️ बैलेंस भेजें', ar: '↔️ إرسال الرصيد', ur: '↔️ بیلنس بھیجیں', id: '↔️ Kirim Saldo', es: '↔️ Enviar Saldo', fr: '↔️ Envoyer le solde', de: '↔️ Guthaben senden', tr: '↔️ Bakiye Gönder', ru: '↔️ Отправить баланс', zh: '↔️ 发送余额', pt: '↔️ Enviar Saldo', ja: '↔️ 残高を送金', ko: '↔️ 잔액 보내기', vi: '↔️ Chuyển số dư', th: '↔️ โอนยอดเงิน', fa: '↔️ ارسال موجودی' },
    'No orders yet': { bn: 'এখনো কোনো অর্ডার নেই', hi: 'अभी तक कोई ऑर्डर नहीं', ar: 'لا توجد طلبات بعد', ur: 'ابھی تک کوئی آرڈر نہیں', id: 'Belum ada pesanan', es: 'Sin pedidos aún', fr: 'Aucune commande', de: 'Noch keine Bestellungen', tr: 'Henüz sipariş yok', ru: 'Заказов пока нет', zh: '暂无订单', pt: 'Sem pedidos ainda', ja: '注文はまだありません', ko: '아직 주문이 없습니다', vi: 'Chưa có đơn hàng', th: 'ยังไม่มีคำสั่งซื้อ', fa: 'هنوز سفارشی ثبت نشده است' },
    'No deposits yet': { bn: 'এখনো কোনো ডিপোজিট নেই', hi: 'अभी तक कोई जमा नहीं', ar: 'لا توجد إيداعات بعد', ur: 'ابھی تک کوئی ڈپازٹ نہیں', id: 'Belum ada deposit', es: 'Sin depósitos aún', fr: 'Aucun dépôt', de: 'Noch keine Einzahlungen', tr: 'Henüz yatırım yok', ru: 'Пополнений пока нет', zh: '暂无充值记录', pt: 'Sem depósitos ainda', ja: '入金履歴はまだありません', ko: '충전 내역이 없습니다', vi: 'Chưa có giao dịch nạp', th: 'ยังไม่มีรายการฝาก', fa: 'هنوز واریزی ثبت نشده است' },
    'No transfers yet': { bn: 'এখনো কোনো ট্রান্সফার নেই', hi: 'अभी तक कोई ट्रांसफर नहीं', ar: 'لا توجد تحويلات بعد', ur: 'ابھی تک کوئی منتقلی نہیں', id: 'Belum ada transfer', es: 'Sin transferencias aún', fr: 'Aucun transfert', de: 'Noch keine Überweisungen', tr: 'Henüz transfer yok', ru: 'Переводов пока нет', zh: '暂无转账记录', pt: 'Sem transferências ainda', ja: '送金履歴はありません', ko: '송금 내역이 없습니다', vi: 'Chưa có giao dịch chuyển', th: 'ยังไม่มีรายการโอน', fa: 'هنوز انتقالی ثبت نشده است' },
    'Add funds to balance': { bn: 'ব্যালেন্সে টাকা যোগ করুন', hi: 'बैलेंस में फंड जोड़ें', ar: 'أضف أموالًا إلى الرصيد', ur: 'بیلنس میں رقم شامل کریں', id: 'Tambah saldo akun', es: 'Agregar fondos al saldo', fr: 'Ajouter des fonds au solde', de: 'Guthaben aufladen', tr: 'Bakiyeye para ekle', ru: 'Пополнить баланс', zh: '向余额充值', pt: 'Adicionar fundos ao saldo', ja: '残高に入金する', ko: '잔액 충전하기', vi: 'Nạp tiền vào tài khoản', th: 'เติมเงินเข้าบัญชี', fa: 'افزایش موجودی' },
    'View orders & credentials': { bn: 'অর্ডার ও ডেলিভারি তথ্য দেখুন', hi: 'ऑर्डर और विवरण देखें', ar: 'عرض الطلبات والبيانات', ur: 'آرڈرز اور تفصیلات دیکھیں', id: 'Lihat pesanan & kredensial', es: 'Ver pedidos y credenciales', fr: 'Voir commandes et identifiants', de: 'Bestellungen & Daten ansehen', tr: 'Siparişleri ve bilgileri gör', ru: 'Просмотр заказов и данных', zh: '查看订单与卡密', pt: 'Ver pedidos e credenciais', ja: '注文と認証情報を表示', ko: '주문 및 정보 보기', vi: 'Xem đơn hàng & thông tin', th: 'ดูคำสั่งซื้อและข้อมูล', fa: 'مشاهده سفارش‌ها و اطلاعات' },
    'Send balance to user': { bn: 'অন্য ইউজারকে ব্যালেন্স পাঠান', hi: 'उपयोगकर्ता को बैलेंस भेजें', ar: 'إرسال رصيد لمستخدم', ur: 'صارف کو بیلنس بھیجیں', id: 'Kirim saldo ke pengguna', es: 'Enviar saldo a usuario', fr: 'Envoyer du solde', de: 'Guthaben an Nutzer senden', tr: 'Kullanıcıya bakiye gönder', ru: 'Перевести баланс пользователю', zh: '向其他用户转账', pt: 'Enviar saldo para usuário', ja: 'ユーザーへ残高送金', ko: '다른 사용자에게 잔액 보내기', vi: 'Gửi số dư cho người dùng', th: 'โอนยอดเงินให้ผู้ใช้อื่น', fa: 'ارسال موجودی به کاربر' },
    'Contact admin': { bn: 'অ্যাডমিনের সাথে যোগাযোগ', hi: 'एडमिन से संपर्क करें', ar: 'تواصل مع المشرف', ur: 'ایڈمن سے رابطہ کریں', id: 'Hubungi admin', es: 'Contactar al admin', fr: 'Contacter l’admin', de: 'Admin kontaktieren', tr: 'Yöneticiyle iletişime geç', ru: 'Связаться с админом', zh: '联系管理员', pt: 'Contatar administrador', ja: '管理者に連絡', ko: '관리자 문의', vi: 'Liên hệ quản trị viên', th: 'ติดต่อผู้ดูแลระบบ', fa: 'تماس با مدیر' },
    'TOTAL ORDERS': { bn: 'মোট অর্ডার', hi: 'कुल ऑर्डर', ar: 'إجمالي الطلبات', ur: 'کل آرڈرز', id: 'TOTAL PESANAN', es: 'PEDIDOS TOTALES', fr: 'TOTAL COMMANDES', de: 'GESAMTBESTELLUNGEN', tr: 'TOPLAM SİPARİŞ', ru: 'ВСЕГО ЗАКАЗОВ', zh: '总订单', pt: 'TOTAL DE PEDIDOS', ja: '総注文数', ko: '총 주문', vi: 'TỔNG ĐƠN HÀNG', th: 'คำสั่งซื้อทั้งหมด', fa: 'کل سفارش‌ها' },
    'TOTAL SPENT': { bn: 'মোট খরচ', hi: 'कुल खर्च', ar: 'إجمالي الإنفاق', ur: 'کل خرچ', id: 'TOTAL PENGELUARAN', es: 'TOTAL GASTADO', fr: 'TOTAL DÉPENSÉ', de: 'GESAMTAUSGABEN', tr: 'TOPLAM HARCAMA', ru: 'ВСЕГО ПОТРАЧЕНО', zh: '累计消费', pt: 'TOTAL GASTO', ja: '総利用額', ko: '총 사용 금액', vi: 'TỔNG CHI TIÊU', th: 'ยอดใช้จ่ายทั้งหมด', fa: 'مجموع هزینه' },
    'ACCOUNT SUMMARY': { bn: 'অ্যাকাউন্ট সারসংক্ষেপ', hi: 'खाता सारांश', ar: 'ملخص الحساب', ur: 'اکاؤنٹ خلاصہ', id: 'RINGKASAN AKUN', es: 'RESUMEN DE CUENTA', fr: 'RÉSUMÉ DU COMPTE', de: 'KONTOÜBERSICHT', tr: 'HESAP ÖZETİ', ru: 'СВОДКА АККАУНТА', zh: '账户概览', pt: 'RESUMO DA CONTA', ja: 'アカウント概要', ko: '계정 요약', vi: 'TÓM TẮT TÀI KHOẢN', th: 'สรุปบัญชี', fa: 'خلاصه حساب' },
    'AVAILABLE BALANCE': { bn: 'উপলব্ধ ব্যালেন্স', hi: 'उपलब्ध शेष राशि', ar: 'الرصيد المتاح', ur: 'دستیاب بیلنس', id: 'SALDO TERSEDIA', es: 'SALDO DISPONIBLE', fr: 'SOLDE DISPONIBLE', de: 'VERFÜGBARES GUTHABEN', tr: 'KULLANILABİLİR BAKİYE', ru: 'ДОСТУПНЫЙ БАЛАНС', zh: '可用余额', pt: 'SALDO DISPONÍVEL', ja: '利用可能残高', ko: '사용 가능 잔액', vi: 'SỐ DƯ KHẢ DỤNG', th: 'ยอดเงินที่ใช้ได้', fa: 'موجودی قابل استفاده' },
    'Redeem Promo Code': { bn: 'প্রোমো কোড রিডিম', hi: 'प्रोमो कोड रिडीम करें', ar: 'استرداد الرمز الترويجي', ur: 'پرومو کوڈ ریڈیم کریں', id: 'Tukar Kode Promo', es: 'Canjear Código Promo', fr: 'Utiliser un code promo', de: 'Promocode einlösen', tr: 'Promosyon Kodu Kullan', ru: 'Активировать промокод', zh: '兑换优惠码', pt: 'Resgatar Cupom', ja: 'プロモコード引換', ko: '프로모션 코드 사용', vi: 'Đổi mã khuyến mãi', th: 'แลกโค้ดโปรโมชั่น', fa: 'دریافت کد تخفیف' },
    'ENTER YOUR PROMO CODE TO CLAIM BALANCE': { bn: 'ব্যালেন্স পেতে আপনার প্রোমো কোড লিখুন', hi: 'बैलेंस पाने के लिए प्रोमो कोड दर्ज करें', ar: 'أدخل الرمز الترويجي لإضافة الرصيد', ur: 'بیلنس حاصل کرنے کے لیے پرومو کوڈ درج کریں', id: 'MASUKKAN KODE PROMO UNTUK KLAIM SALDO', es: 'INGRESA TU CÓDIGO PROMO PARA RECLAMAR SALDO', fr: 'ENTREZ VOTRE CODE PROMO POUR CRÉDITER', de: 'PROMOCODE FÜR GUTHABEN EINGEBEN', tr: 'BAKİYE KAZANMAK İÇİN KODU GİRİN', ru: 'ВВЕДИТЕ ПРОМОКОД ДЛЯ ПОПОЛНЕНИЯ', zh: '输入优惠码领取余额', pt: 'DIGITE SEU CUPOM PARA RESGATAR SALDO', ja: 'コードを入力して残高を獲得', ko: '프로모션 코드를 입력해 잔액을 받으세요', vi: 'NHẬP MÃ KHUYẾN MÃI ĐỂ NHẬN SỐ DƯ', th: 'กรอกโค้ดโปรโมชั่นเพื่อรับยอดเงิน', fa: 'کد تخفیف را برای دریافت موجودی وارد کنید' },
    'Claim Reward': { bn: 'রিওয়ার্ড নিন', hi: 'इनाम पाएं', ar: 'المطالبة بالمكافأة', ur: 'انعام حاصل کریں', id: 'Klaim Hadiah', es: 'Reclamar Recompensa', fr: 'Réclamer la récompense', de: 'Belohnung einlösen', tr: 'Ödülü Al', ru: 'Получить награду', zh: '领取奖励', pt: 'Resgatar Recompensa', ja: '報酬を受け取る', ko: '보상 받기', vi: 'Nhận thưởng', th: 'รับรางวัล', fa: 'دریافت پاداش' },
    'AVAILABLE ITEMS': { bn: 'উপলব্ধ প্রোডাক্ট', hi: 'उपलब्ध उत्पाद', ar: 'المنتجات المتاحة', ur: 'دستیاب اشیاء', id: 'ITEM TERSEDIA', es: 'ARTÍCULOS DISPONIBLES', fr: 'ARTICLES DISPONIBLES', de: 'VERFÜGBARE ARTIKEL', tr: 'MEVCUT ÜRÜNLER', ru: 'ДОСТУПНЫЕ ТОВАРЫ', zh: '可用商品', pt: 'ITENS DISPONÍVEIS', ja: '利用可能な商品', ko: '구매 가능한 상품', vi: 'SẢN PHẨM HIỆN CÓ', th: 'สินค้าที่พร้อมจำหน่าย', fa: 'محصولات موجود' },
    'WHOLESALE RESELLER': { bn: 'হোলসেল রিসেলার', hi: 'होलसेल रीसेलर', ar: 'موزع الجملة', ur: 'ہول سیل ری سیلر', id: 'RESELLER GROSIR', es: 'REVENDEDOR MAYORISTA', fr: 'REVENDEUR GROSSISTE', de: 'GROSSHANDEL-RESELLER', tr: 'TOPTAN SATICI', ru: 'ОПТОВЫЙ РЕСЕЛЛЕР', zh: '批发分销商', pt: 'REVENDEDOR ATACADO', ja: '卸売リセラー', ko: '도매 리셀러', vi: 'ĐẠI LÝ BÁN BUÔN', th: 'ตัวแทนขายส่ง', fa: 'فروشنده عمده' },
    'WHOLESALE CATALOG': { bn: 'হোলসেল ক্যাটালগ', hi: 'होलसेल कैटलॉग', ar: 'كتالوج الجملة', ur: 'ہول سیل کیٹلاگ', id: 'KATALOG GROSIR', es: 'CATÁLOGO MAYORISTA', fr: 'CATALOGUE GROSSISTE', de: 'GROSSHANDELSKATALOG', tr: 'TOPTAN KATALOG', ru: 'ОПТОВЫЙ КАТАЛОГ', zh: '批发目录', pt: 'CATÁLOGO ATACADO', ja: '卸売カタログ', ko: '도매 카탈로그', vi: 'DANH MỤC BÁN SỈ', th: 'แคตตาล็อกขายส่ง', fa: 'کاتالوگ عمده' },
    '📥 Download .TXT': { bn: '📥 .TXT ডাউনলোড করুন', hi: '📥 .TXT डाउनलोड करें', ar: '📥 تنزيل .TXT', ur: '📥 .TXT ڈاؤن لوڈ کریں', id: '📥 Unduh .TXT', es: '📥 Descargar .TXT', fr: '📥 Télécharger .TXT', de: '📥 .TXT herunterladen', tr: '📥 .TXT İndir', ru: '📥 Скачать .TXT', zh: '📥 下载 .TXT', pt: '📥 Baixar .TXT', ja: '📥 .TXT をダウンロード', ko: '📥 .TXT 다운로드', vi: '📥 Tải xuống .TXT', th: '📥 ดาวน์โหลด .TXT', fa: '📥 دانلود .TXT' },
    'Open Inside Telegram': { bn: 'টেলিগ্রামের ভেতরে খুলুন', hi: 'टेलीग्राम के अंदर खोलें', ar: 'افتح داخل تيليجرام', ur: 'ٹیلی گرام کے اندر کھولیں', id: 'Buka di Dalam Telegram', es: 'Abrir dentro de Telegram', fr: 'Ouvrir dans Telegram', de: 'In Telegram öffnen', tr: 'Telegram İçinde Aç', ru: 'Открыть в Telegram', zh: '在 Telegram 内打开', pt: 'Abrir no Telegram', ja: 'Telegram内で開く', ko: 'Telegram에서 열기', vi: 'Mở trong Telegram', th: 'เปิดใน Telegram', fa: 'در تلگرام باز کنید' },
    'Open in Telegram': { bn: 'টেলিগ্রামে খুলুন', hi: 'टेलीग्राम में खोलें', ar: 'افتح في تيليجرام', ur: 'ٹیلی گرام میں کھولیں', id: 'Buka di Telegram', es: 'Abrir en Telegram', fr: 'Ouvrir sur Telegram', de: 'In Telegram öffnen', tr: 'Telegram’da Aç', ru: 'Открыть в Telegram', zh: '在 Telegram 中打开', pt: 'Abrir no Telegram', ja: 'Telegramで開く', ko: 'Telegram으로 열기', vi: 'Mở bằng Telegram', th: 'เปิดด้วย Telegram', fa: 'باز کردن در تلگرام' },
    'Premium Tier': { bn: 'প্রিমিয়াম টিয়ার', hi: 'प्रीमियम टियर', ar: 'الفئة المميزة', ur: 'پریمیم ٹائر', id: 'Tier Premium', es: 'Nivel Premium', fr: 'Niveau Premium', de: 'Premium-Stufe', tr: 'Premium Seviye', ru: 'Премиум-уровень', zh: '高级会员', pt: 'Nível Premium', ja: 'プレミアムティア', ko: '프리미엄 등급', vi: 'Hạng Cao Cấp', th: 'ระดับพรีเมียม', fa: 'سطح ویژه' },
    'Basic Tier': { bn: 'বেসিক টিয়ার', hi: 'बेसिक टियर', ar: 'الفئة الأساسية', ur: 'بنیادی ٹائر', id: 'Tier Dasar', es: 'Nivel Básico', fr: 'Niveau Basique', de: 'Basis-Stufe', tr: 'Temel Seviye', ru: 'Базовый уровень', zh: '基础会员', pt: 'Nível Básico', ja: 'ベーシックティア', ko: '기본 등급', vi: 'Hạng Cơ Bản', th: 'ระดับพื้นฐาน', fa: 'سطح پایه' },
    'Weekly': { bn: 'সাপ্তাহিক', hi: 'साप्ताहिक', ar: 'أسبوعي', ur: 'ہفتہ وار', id: 'Mingguan', es: 'Semanal', fr: 'Hebdomadaire', de: 'Wöchentlich', tr: 'Haftalık', ru: 'Еженедельно', zh: '每周', pt: 'Semanal', ja: '週間', ko: '주간', vi: 'Hàng tuần', th: 'รายสัปดาห์', fa: 'هفتگی' },
    'Monthly': { bn: 'মাসিক', hi: 'मासिक', ar: 'شهري', ur: 'ماہانہ', id: 'Bulanan', es: 'Mensual', fr: 'Mensuel', de: 'Monatlich', tr: 'Aylık', ru: 'Ежемесячно', zh: '每月', pt: 'Mensal', ja: '月間', ko: '월간', vi: 'Hàng tháng', th: 'รายเดือน', fa: 'ماهانه' },
    'Your Rank': { bn: 'আপনার র‍্যাঙ্ক', hi: 'आपकी रैंक', ar: 'ترتيبك', ur: 'آپ کا رینک', id: 'Peringkat Anda', es: 'Tu Rango', fr: 'Votre Rang', de: 'Dein Rang', tr: 'Sıralaman', ru: 'Ваш ранг', zh: '您的排名', pt: 'Sua Posição', ja: 'あなたの順位', ko: '내 순위', vi: 'Hạng của bạn', th: 'อันดับของคุณ', fa: 'رتبه شما' },
    'INVITE & EARN': { bn: 'আমন্ত্রণ ও আয়', hi: 'आमंत्रित करें और कमाएं', ar: 'ادعُ واكسب', ur: 'دعوت دیں اور کمائیں', id: 'UNDANG & HASILKAN', es: 'INVITA Y GANA', fr: 'INVITER & GAGNER', de: 'EINLADEN & VERDIENEN', tr: 'DAVET ET VE KAZAN', ru: 'ПРИГЛАСИТЬ И ЗАРАБОТАТЬ', zh: '邀请赚钱', pt: 'CONVIDE E GANHE', ja: '招待して稼ぐ', ko: '초대하고 적립', vi: 'MỜI & NHẬN THƯỞNG', th: 'เชิญและรับรายได้', fa: 'دعوت و کسب درآمد' },
    'Invited Users': { bn: 'আমন্ত্রিত ইউজার', hi: 'आमंत्रित उपयोगकर्ता', ar: 'المستخدمون المدعوون', ur: 'مدعو صارفین', id: 'Pengguna Diundang', es: 'Usuarios Invitados', fr: 'Utilisateurs Invités', de: 'Eingeladene Nutzer', tr: 'Davet Edilenler', ru: 'Приглашённые', zh: '已邀请用户', pt: 'Usuários Convidados', ja: '招待済みユーザー', ko: '초대된 사용자', vi: 'Người đã mời', th: 'ผู้ใช้ที่เชิญแล้ว', fa: 'کاربران دعوت‌شده' },
    'Referral Earnings': { bn: 'রেফারেল আয়', hi: 'रेफरल कमाई', ar: 'أرباح الإحالة', ur: 'ریفرل کمائی', id: 'Penghasilan Referral', es: 'Ganancias por Referidos', fr: 'Gains de Parrainage', de: 'Empfehlungseinnahmen', tr: 'Referans Kazancı', ru: 'Доход с рефералов', zh: '推荐收益', pt: 'Ganhos de Indicação', ja: '紹介収益', ko: '추천 수익', vi: 'Thu nhập giới thiệu', th: 'รายได้จากการแนะนำ', fa: 'درآمد معرفی' },
    'Your Referral Link': { bn: 'আপনার রেফারেল লিংক', hi: 'आपका रेफरल लिंक', ar: 'رابط الإحالة الخاص بك', ur: 'آپ کا ریفرل لنک', id: 'Tautan Referral Anda', es: 'Tu Enlace de Referido', fr: 'Votre Lien de Parrainage', de: 'Dein Empfehlungslink', tr: 'Referans Bağlantınız', ru: 'Ваша реферальная ссылка', zh: '您的推荐链接', pt: 'Seu Link de Indicação', ja: '紹介リンク', ko: '내 추천 링크', vi: 'Liên kết giới thiệu', th: 'ลิงก์แนะนำของคุณ', fa: 'لینک دعوت شما' },
    '📋 Copy Link': { bn: '📋 লিংক কপি করুন', hi: '📋 लिंक कॉपी करें', ar: '📋 نسخ الرابط', ur: '📋 لنک کاپی کریں', id: '📋 Salin Tautan', es: '📋 Copiar Enlace', fr: '📋 Copier le lien', de: '📋 Link kopieren', tr: '📋 Bağlantıyı Kopyala', ru: '📋 Копировать ссылку', zh: '📋 复制链接', pt: '📋 Copiar Link', ja: '📋 リンクをコピー', ko: '📋 링크 복사', vi: '📋 Sao chép liên kết', th: '📋 คัดลอกลิงก์', fa: '📋 کپی لینک' },
    'Share': { bn: 'শেয়ার করুন', hi: 'शेयर करें', ar: 'مشاركة', ur: 'شیئر کریں', id: 'Bagikan', es: 'Compartir', fr: 'Partager', de: 'Teilen', tr: 'Paylaş', ru: 'Поделиться', zh: '分享', pt: 'Compartilhar', ja: '共有', ko: '공유', vi: 'Chia sẻ', th: 'แชร์', fa: 'اشتراک‌گذاری' },
    'REFERRED FRIENDS': { bn: 'আমন্ত্রিত বন্ধুরা', hi: 'रेफर किए गए मित्र', ar: 'الأصدقاء المدعوون', ur: 'حوالہ کردہ دوست', id: 'TEMAN YANG DIUNDANG', es: 'AMIGOS REFERIDOS', fr: 'AMIS PARRAINÉS', de: 'EMPFOHLENE FREUNDE', tr: 'DAVET EDİLEN ARKADAŞLAR', ru: 'ПРИГЛАШЁННЫЕ ДРУЗЬЯ', zh: '已邀请好友', pt: 'AMIGOS INDICADOS', ja: '紹介した友達', ko: '추천한 친구', vi: 'BẠN BÈ ĐÃ MỜI', th: 'เพื่อนที่แนะนำ', fa: 'دوستان دعوت‌شده' },
    'Mark all read': { bn: 'সব পড়া হয়েছে দিন', hi: 'सभी पठित चिह्नित करें', ar: 'تحديد الكل كمقروء', ur: 'سب کو پڑھا ہوا نشان زد کریں', id: 'Tandai semua dibaca', es: 'Marcar todo leído', fr: 'Tout marquer comme lu', de: 'Alle als gelesen markieren', tr: 'Tümünü okundu say', ru: 'Прочитать все', zh: '全部标为已读', pt: 'Marcar tudo como lido', ja: 'すべて既読にする', ko: '모두 읽음 표시', vi: 'Đánh dấu đã đọc hết', th: 'อ่านทั้งหมดแล้ว', fa: 'علامت همه به عنوان خوانده‌شده' },

    // Bot Server & Client Quota Sandbox
    'Total CPU': { bn: 'মোট CPU', hi: 'कुल CPU', ar: 'إجمالي المعالج', ur: 'کل CPU', id: 'Total CPU', es: 'CPU Total', fr: 'CPU Total', de: 'Gesamt-CPU', tr: 'Toplam CPU', ru: 'Всего CPU', zh: '总 CPU', pt: 'CPU Total', ja: '総CPU', ko: '총 CPU', vi: 'Tổng CPU', th: 'CPU ทั้งหมด', fa: 'کل CPU' },
    'Total RAM': { bn: 'মোট RAM', hi: 'कुल RAM', ar: 'إجمالي الذاكرة', ur: 'کل RAM', id: 'Total RAM', es: 'RAM Total', fr: 'RAM Totale', de: 'Gesamt-RAM', tr: 'Toplam RAM', ru: 'Всего ОЗУ', zh: '总内存', pt: 'RAM Total', ja: '総RAM', ko: '총 RAM', vi: 'Tổng RAM', th: 'RAM ทั้งหมด', fa: 'کل رم' },
    'Total Storage': { bn: 'মোট স্টোরেজ', hi: 'कुल स्टोरेज', ar: 'إجمالي التخزين', ur: 'کل اسٹوریج', id: 'Total Penyimpanan', es: 'Almacenamiento Total', fr: 'Stockage Total', de: 'Gesamtspeicher', tr: 'Toplam Depolama', ru: 'Всего памяти', zh: '总存储', pt: 'Armazenamento Total', ja: '総ストレージ', ko: '총 스토리지', vi: 'Tổng lưu trữ', th: 'พื้นที่เก็บข้อมูลทั้งหมด', fa: 'کل فضا' },
    'Allocated CPU': { bn: 'বরাদ্দকৃত CPU', hi: 'आवंटित CPU', ar: 'المعالج المخصص', ur: 'مختص CPU', id: 'CPU Dialokasikan', es: 'CPU Asignada', fr: 'CPU Alloué', de: 'Zugewiesene CPU', tr: 'Ayrılan CPU', ru: 'Выделено CPU', zh: '分配的 CPU', pt: 'CPU Alocada', ja: '割り当てCPU', ko: '할당된 CPU', vi: 'CPU được cấp', th: 'CPU ที่จัดสรร', fa: 'CPU اختصاص‌یافته' },
    'Allocated RAM': { bn: 'বরাদ্দকৃত RAM', hi: 'आवंटित RAM', ar: 'الذاكرة المخصصة', ur: 'مختص RAM', id: 'RAM Dialokasikan', es: 'RAM Asignada', fr: 'RAM Allouée', de: 'Zugewiesener RAM', tr: 'Ayrılan RAM', ru: 'Выделено ОЗУ', zh: '分配的内存', pt: 'RAM Alocada', ja: '割り当てRAM', ko: '할당된 RAM', vi: 'RAM được cấp', th: 'RAM ที่จัดสรร', fa: 'رم اختصاص‌یافته' },
    'Allocated Storage': { bn: 'বরাদ্দকৃত স্টোরেজ', hi: 'आवंटित स्टोरेज', ar: 'التخزين المخصص', ur: 'مختص اسٹوریج', id: 'Penyimpanan Dialokasikan', es: 'Almacenamiento Asignado', fr: 'Stockage Alloué', de: 'Zugewiesener Speicher', tr: 'Ayrılan Depolama', ru: 'Выделено места', zh: '分配的存储', pt: 'Armazenamento Alocado', ja: '割り当てストレージ', ko: '할당된 스토리지', vi: 'Lưu trữ được cấp', th: 'พื้นที่ที่จัดสรร', fa: 'فضای اختصاص‌یافته' },
    'Used CPU': { bn: 'ব্যবহৃত CPU', hi: 'उपयोग किया गया CPU', ar: 'المعالج المستخدم', ur: 'استعمال شدہ CPU', id: 'CPU Terpakai', es: 'CPU Usada', fr: 'CPU Utilisé', de: 'Genutzte CPU', tr: 'Kullanılan CPU', ru: 'Использовано CPU', zh: '已用 CPU', pt: 'CPU Usada', ja: '使用CPU', ko: '사용된 CPU', vi: 'CPU đã dùng', th: 'CPU ที่ใช้', fa: 'CPU مصرفی' },
    'Used RAM': { bn: 'ব্যবহৃত RAM', hi: 'उपयोग की गई RAM', ar: 'الذاكرة المستخدمة', ur: 'استعمال شدہ RAM', id: 'RAM Terpakai', es: 'RAM Usada', fr: 'RAM Utilisée', de: 'Genutzter RAM', tr: 'Kullanılan RAM', ru: 'Использовано ОЗУ', zh: '已用内存', pt: 'RAM Usada', ja: '使用RAM', ko: '사용된 RAM', vi: 'RAM đã dùng', th: 'RAM ที่ใช้', fa: 'رم مصرفی' },
    'Used Storage': { bn: 'ব্যবহৃত স্টোরেজ', hi: 'उपयोग किया गया स्टोरेज', ar: 'التخزين المستخدم', ur: 'استعمال شدہ اسٹوریج', id: 'Penyimpanan Terpakai', es: 'Almacenamiento Usado', fr: 'Stockage Utilisé', de: 'Genutzter Speicher', tr: 'Kullanılan Depolama', ru: 'Использовано места', zh: '已用存储', pt: 'Armazenamento Usado', ja: '使用ストレージ', ko: '사용된 스토리지', vi: 'Lưu trữ đã dùng', th: 'พื้นที่ที่ใช้', fa: 'فضای مصرفی' },
    'Expiry Date': { bn: 'মেয়াদ শেষের তারিখ', hi: 'समाप्ति तिथि', ar: 'تاريخ الانتهاء', ur: 'ختم ہونے کی تاریخ', id: 'Tanggal Kedaluwarsa', es: 'Fecha de Vencimiento', fr: 'Date d’expiration', de: 'Ablaufdatum', tr: 'Bitiş Tarihi', ru: 'Срок действия', zh: '到期日期', pt: 'Data de Validade', ja: '有効期限', ko: '만료일', vi: 'Ngày hết hạn', th: 'วันหมดอายุ', fa: 'تاریخ انقضا' },
    'Plan': { bn: 'প্ল্যান', hi: 'प्लान', ar: 'الخطة', ur: 'پلان', id: 'Paket', es: 'Plan', fr: 'Forfait', de: 'Tarif', tr: 'Plan', ru: 'Тариф', zh: '套餐', pt: 'Plano', ja: 'プラン', ko: '요금제', vi: 'Gói', th: 'แพ็กเกจ', fa: 'طرح' },
    'Live load': { bn: 'লাইভ লোড', hi: 'लाइव लोड', ar: 'الحمل المباشر', ur: 'لائیو لوڈ', id: 'Beban Langsung', es: 'Carga en vivo', fr: 'Charge en direct', de: 'Live-Auslastung', tr: 'Canlı Yük', ru: 'Текущая нагрузка', zh: '实时负载', pt: 'Carga ao vivo', ja: 'ライブ負荷', ko: '실시간 부하', vi: 'Tải trực tiếp', th: 'โหลดสด', fa: 'بار زنده' },
    'Start': { bn: 'চালু করুন', hi: 'शुरू करें', ar: 'تشغيل', ur: 'شروع کریں', id: 'Mulai', es: 'Iniciar', fr: 'Démarrer', de: 'Starten', tr: 'Başlat', ru: 'Запустить', zh: '启动', pt: 'Iniciar', ja: '開始', ko: '시작', vi: 'Khởi động', th: 'เริ่มทำงาน', fa: 'شروع' },
    'Stop': { bn: 'বন্ধ করুন', hi: 'रोकें', ar: 'إيقاف', ur: 'روکیں', id: 'Hentikan', es: 'Detener', fr: 'Arrêter', de: 'Stoppen', tr: 'Durdur', ru: 'Остановить', zh: '停止', pt: 'Parar', ja: '停止', ko: '중지', vi: 'Dừng', th: 'หยุด', fa: 'توقف' },
    'Restart': { bn: 'রিস্টার্ট করুন', hi: 'रीस्टार्ट करें', ar: 'إعادة تشغيل', ur: 'ری اسٹارٹ کریں', id: 'Mulai Ulang', es: 'Reiniciar', fr: 'Redémarrer', de: 'Neustarten', tr: 'Yeniden Başlat', ru: 'Перезапустить', zh: '重启', pt: 'Reiniciar', ja: '再起動', ko: '재시작', vi: 'Khởi động lại', th: 'รีสตาร์ท', fa: 'راه‌اندازی مجدد' },
    'Force Stop': { bn: 'ফোর্স স্টপ', hi: 'फ़ोर्स स्टॉप', ar: 'إيقاف إجباري', ur: 'زبردستی بند کریں', id: 'Paksa Berhenti', es: 'Forzar Cierre', fr: 'Arrêt forcé', de: 'Beenden erzwingen', tr: 'Zorla Durdur', ru: 'Принудительно', zh: '强制停止', pt: 'Forçar Parada', ja: '強制停止', ko: '강제 중지', vi: 'Buộc dừng', th: 'บังคับหยุด', fa: 'توقف اجباری' },
    'Clear bot.log': { bn: 'bot.log মুছুন', hi: 'bot.log साफ़ करें', ar: 'مسح bot.log', ur: 'bot.log صاف کریں', id: 'Bersihkan bot.log', es: 'Limpiar bot.log', fr: 'Effacer bot.log', de: 'bot.log leeren', tr: 'bot.log Temizle', ru: 'Очистить bot.log', zh: '清空 bot.log', pt: 'Limpar bot.log', ja: 'bot.log を消去', ko: 'bot.log 지우기', vi: 'Xóa bot.log', th: 'ล้าง bot.log', fa: 'پاک کردن bot.log' },
    'Bot is RUNNING': { bn: 'বট চালু আছে', hi: 'बॉट चल रहा है', ar: 'البوت قيد التشغيل', ur: 'بوٹ چل رہا ہے', id: 'Bot sedang BERJALAN', es: 'Bot en EJECUCIÓN', fr: 'Bot EN LIGNE', de: 'Bot LÄUFT', tr: 'Bot ÇALIŞIYOR', ru: 'Бот РАБОТАЕТ', zh: '机器人运行中', pt: 'Bot ATIVO', ja: 'ボット稼働中', ko: '봇 실행 중', vi: 'Bot đang CHẠY', th: 'บอทกำลังทำงาน', fa: 'ربات در حال اجراست' },
    'Bot is STOPPED': { bn: 'বট বন্ধ আছে', hi: 'बॉट रुका हुआ है', ar: 'البوت متوقف', ur: 'بوٹ رکا ہوا ہے', id: 'Bot BERHENTI', es: 'Bot DETENIDO', fr: 'Bot ARRÊTÉ', de: 'Bot GESTOPPT', tr: 'Bot DURDURULDU', ru: 'Бот ОСТАНОВЛЕН', zh: '机器人已停止', pt: 'Bot PARADO', ja: 'ボット停止中', ko: '봇 중지됨', vi: 'Bot đã DỪNG', th: 'บอทหยุดทำงาน', fa: 'ربات متوقف است' },
    'Checking…': { bn: 'যাচাই হচ্ছে…', hi: 'जाँच हो रही है…', ar: 'جارٍ الفحص…', ur: 'جانچ ہو رہی ہے…', id: 'Memeriksa…', es: 'Comprobando…', fr: 'Vérification…', de: 'Prüfe…', tr: 'Kontrol ediliyor…', ru: 'Проверка…', zh: '检查中…', pt: 'Verificando…', ja: '確認中…', ko: '확인 중…', vi: 'Đang kiểm tra…', th: 'กำลังตรวจสอบ…', fa: 'در حال بررسی…' },
    '24/7 Cloud Auto-Keepalive': { bn: '২৪/৭ ক্লাউড অটো-কিপঅ্যালাইভ', hi: '24/7 क्लाउड ऑटो-कीपअलाइव', ar: 'تشغيل سحابي مستمر 24/7', ur: '24/7 کلاؤڈ آٹو کیپ الائیو', id: 'Cloud Keep-Alive 24/7', es: 'Cloud Auto-Keepalive 24/7', fr: 'Maintien Cloud 24/7', de: '24/7 Cloud Keep-Alive', tr: '7/24 Bulut Canlı Tutma', ru: 'Облачный 24/7 контроль', zh: '24/7 云端保活', pt: 'Cloud Keepalive 24/7', ja: '24/7 クラウド常時稼働', ko: '24/7 클라우드 자동 유지', vi: 'Duy trì đám mây 24/7', th: 'ระบบรันต่อเนื่อง 24/7', fa: 'پایش ابری ۲۴/۷' },
    'Strict Quota Sandbox': { bn: 'কঠোর কোটা স্যান্ডবক্স', hi: 'सख्त कोटा सैंडबॉक्स', ar: 'صندوق الحماية بالحصص', ur: 'سخت کوٹہ سینڈ باکس', id: 'Sandbox Kuota Ketat', es: 'Sandbox de Cuota Estricta', fr: 'Sandbox Quota Strict', de: 'Strenge Kontingent-Sandbox', tr: 'Katı Kota Koruması', ru: 'Изолированная песочница', zh: '严格配额沙盒', pt: 'Sandbox de Cota Estrita', ja: '厳格クォータサンドボックス', ko: '엄격한 할당량 샌드박스', vi: 'Hộp cát hạn mức nghiêm ngặt', th: 'แซนด์บ็อกซ์จำกัดโควตา', fa: 'محیط ایزوله سهمیه' },
    'CPU Allocation': { bn: 'CPU বরাদ্দ', hi: 'CPU आवंटन', ar: 'تخصيص المعالج', ur: 'CPU تخصیص', id: 'Alokasi CPU', es: 'Asignación de CPU', fr: 'Allocation CPU', de: 'CPU-Zuweisung', tr: 'CPU Tahsisi', ru: 'Квота CPU', zh: 'CPU 配额', pt: 'Alocação de CPU', ja: 'CPU割り当て', ko: 'CPU 할당', vi: 'Phân bổ CPU', th: 'การจัดสรร CPU', fa: 'سهمیه CPU' },
    'RAM Allocation': { bn: 'RAM বরাদ্দ', hi: 'RAM आवंटन', ar: 'تخصيص الذاكرة', ur: 'RAM تخصیص', id: 'Alokasi RAM', es: 'Asignación de RAM', fr: 'Allocation RAM', de: 'RAM-Zuweisung', tr: 'RAM Tahsisi', ru: 'Квота ОЗУ', zh: '内存配额', pt: 'Alocação de RAM', ja: 'RAM割り当て', ko: 'RAM 할당', vi: 'Phân bổ RAM', th: 'การจัดสรร RAM', fa: 'سهمیه رم' },
    'Disk Storage Quota': { bn: 'ডিস্ক স্টোরেজ কোটা', hi: 'डिस्क स्टोरेज कोटा', ar: 'حصة التخزين', ur: 'ڈسک اسٹوریج کوٹہ', id: 'Kuota Penyimpanan', es: 'Cuota de Almacenamiento', fr: 'Quota de stockage', de: 'Speicherkontingent', tr: 'Disk Depolama Kotası', ru: 'Квота диска', zh: '磁盘存储配额', pt: 'Cota de Armazenamento', ja: 'ディスク容量クォータ', ko: '디스크 저장 할당량', vi: 'Hạn mức lưu trữ', th: 'โควตาพื้นที่เก็บข้อมูล', fa: 'سهمیه فضای دیسک' },
    'Contact Super Admin': { bn: 'সুপার অ্যাডমিনের সাথে যোগাযোগ', hi: 'सुपर एडमिन से संपर्क करें', ar: 'تواصل مع المشرف العام', ur: 'سپر ایڈمن سے رابطہ کریں', id: 'Hubungi Super Admin', es: 'Contactar al Super Admin', fr: 'Contacter Super Admin', de: 'Super-Admin kontaktieren', tr: 'Süper Yöneticiyle İletişim', ru: 'Связаться с суперадмином', zh: '联系超级管理员', pt: 'Contatar Super Admin', ja: 'スーパー管理者に連絡', ko: '슈퍼 관리자 문의', vi: 'Liên hệ Siêu quản trị', th: 'ติดต่อผู้ดูแลระดับสูง', fa: 'تماس با مدیر کل' },
    'Workspace Alert': { bn: 'ওয়ার্কস্পেস সতর্কতা', hi: 'वर्कस्पेस अलर्ट', ar: 'تنبيه مساحة العمل', ur: 'ورک اسپیس الرٹ', id: 'Peringatan Ruang Kerja', es: 'Alerta del Espacio', fr: 'Alerte espace de travail', de: 'Workspace-Warnung', tr: 'Çalışma Alanı Uyarısı', ru: 'Предупреждение', zh: '工作区告警', pt: 'Alerta do Workspace', ja: 'ワークスペース警告', ko: '작업 공간 알림', vi: 'Cảnh báo không gian', th: 'การแจ้งเตือนพื้นที่ทำงาน', fa: 'هشدار فضای کاری' },
    'Workspace Shell': { bn: 'ওয়ার্কস্পেস শেল', hi: 'वर्कस्पेस शेल', ar: 'طرفية مساحة العمل', ur: 'ورک اسپیس شیل', id: 'Shell Ruang Kerja', es: 'Shell del Espacio', fr: 'Shell de l’espace', de: 'Workspace-Shell', tr: 'Çalışma Alanı Kabuğu', ru: 'Оболочка рабочей области', zh: '工作区终端', pt: 'Shell do Workspace', ja: 'ワークスペースシェル', ko: '작업 공간 셸', vi: 'Shell không gian làm việc', th: 'เชลล์พื้นที่ทำงาน', fa: 'پوسته فضای کاری' },
    'Restart Bot': { bn: 'বট রিস্টার্ট', hi: 'बॉट रीस्टार्ट', ar: 'إعادة تشغيل البوت', ur: 'بوٹ ری اسٹارٹ', id: 'Mulai Ulang Bot', es: 'Reiniciar Bot', fr: 'Redémarrer le Bot', de: 'Bot neu starten', tr: 'Botu Yeniden Başlat', ru: 'Перезапустить бота', zh: '重启机器人', pt: 'Reiniciar Bot', ja: 'ボットを再起動', ko: '봇 재시작', vi: 'Khởi động lại Bot', th: 'รีสตาร์ทบอท', fa: 'راه‌اندازی مجدد ربات' },
    'Bot Log': { bn: 'বট লগ', hi: 'बॉट लॉग', ar: 'سجل البوت', ur: 'بوٹ لاگ', id: 'Log Bot', es: 'Registro del Bot', fr: 'Journal du Bot', de: 'Bot-Log', tr: 'Bot Günlüğü', ru: 'Лог бота', zh: '机器人日志', pt: 'Log do Bot', ja: 'ボットログ', ko: '봇 로그', vi: 'Nhật ký Bot', th: 'บันทึกบอท', fa: 'گزارش ربات' },
    'Clear': { bn: 'পরিষ্কার করুন', hi: 'साफ़ करें', ar: 'مسح', ur: 'صاف کریں', id: 'Bersihkan', es: 'Limpiar', fr: 'Effacer', de: 'Leeren', tr: 'Temizle', ru: 'Очистить', zh: '清空', pt: 'Limpar', ja: '消去', ko: '지우기', vi: 'Xóa', th: 'ล้าง', fa: 'پاک کردن' },
    'Workspace Files': { bn: 'ওয়ার্কস্পেস ফাইল', hi: 'वर्कस्पेस फ़ाइलें', ar: 'ملفات مساحة العمل', ur: 'ورک اسپیس فائلیں', id: 'File Ruang Kerja', es: 'Archivos del Espacio', fr: 'Fichiers de l’espace', de: 'Workspace-Dateien', tr: 'Çalışma Alanı Dosyaları', ru: 'Файлы пространства', zh: '工作区文件', pt: 'Arquivos do Workspace', ja: 'ワークスペースファイル', ko: '작업 공간 파일', vi: 'Tệp không gian làm việc', th: 'ไฟล์พื้นที่ทำงาน', fa: 'فایل‌های فضای کاری' },
    'Logs & Errors': { bn: 'লগ ও ত্রুটি', hi: 'लॉग और त्रुटियाँ', ar: 'السجلات والأخطاء', ur: 'لاگز اور خرابیاں', id: 'Log & Kesalahan', es: 'Registros y Errores', fr: 'Journaux et Erreurs', de: 'Protokolle & Fehler', tr: 'Günlükler ve Hatalar', ru: 'Логи и ошибки', zh: '日志与错误', pt: 'Logs e Erros', ja: 'ログとエラー', ko: '로그 및 오류', vi: 'Nhật ký & Lỗi', th: 'บันทึกและข้อผิดพลาด', fa: 'گزارش‌ها و خطاها' },
    'Quota & Storage': { bn: 'কোটা ও স্টোরেজ', hi: 'कोटा और स्टोरेज', ar: 'الحصة والتخزين', ur: 'کوٹہ اور اسٹوریج', id: 'Kuota & Penyimpanan', es: 'Cuota y Almacenamiento', fr: 'Quota et Stockage', de: 'Kontingent & Speicher', tr: 'Kota ve Depolama', ru: 'Квота и место', zh: '配额与存储', pt: 'Cota e Armazenamento', ja: 'クォータと容量', ko: '할당량 및 스토리지', vi: 'Hạn mức & Lưu trữ', th: 'โควตาและพื้นที่', fa: 'سهمیه و فضا' },
    'Database Health': { bn: 'ডাটাবেস অবস্থা', hi: 'डेटाबेस स्थिति', ar: 'صحة قاعدة البيانات', ur: 'ڈیٹابیس صحت', id: 'Kesehatan Basis Data', es: 'Salud de la Base', fr: 'État de la base', de: 'Datenbankzustand', tr: 'Veritabanı Sağlığı', ru: 'Состояние БД', zh: '数据库健康', pt: 'Saúde do Banco', ja: 'データベース状態', ko: '데이터베이스 상태', vi: 'Tình trạng cơ sở dữ liệu', th: 'สุขภาพฐานข้อมูล', fa: 'سلامت پایگاه داده' },
    'Confirm Action': { bn: 'কাজটি নিশ্চিত করুন', hi: 'कार्रवाई की पुष्टि करें', ar: 'تأكيد الإجراء', ur: 'کارروائی کی تصدیق کریں', id: 'Konfirmasi Tindakan', es: 'Confirmar Acción', fr: 'Confirmer l’action', de: 'Aktion bestätigen', tr: 'İşlemi Onayla', ru: 'Подтвердить действие', zh: '确认操作', pt: 'Confirmar Ação', ja: '操作を確認', ko: '작업 확인', vi: 'Xác nhận thao tác', th: 'ยืนยันการดำเนินการ', fa: 'تایید عملیات' },
    'Confirm': { bn: 'নিশ্চিত করুন', hi: 'पुष्टि करें', ar: 'تأكيد', ur: 'تصدیق کریں', id: 'Konfirmasi', es: 'Confirmar', fr: 'Confirmer', de: 'Bestätigen', tr: 'Onayla', ru: 'Подтвердить', zh: '确认', pt: 'Confirmar', ja: '確認', ko: '확인', vi: 'Xác nhận', th: 'ยืนยัน', fa: 'تایید' },
    'Terminal Locked': { bn: 'টার্মিনাল লক করা আছে', hi: 'टर्मिनल लॉक है', ar: 'الطرفية مقفلة', ur: 'ٹرمینل مقفل ہے', id: 'Terminal Terkunci', es: 'Terminal Bloqueado', fr: 'Terminal verrouillé', de: 'Terminal gesperrt', tr: 'Terminal Kilitli', ru: 'Терминал заблокирован', zh: '终端已锁定', pt: 'Terminal Bloqueado', ja: 'ターミナルロック中', ko: '터미널 잠금', vi: 'Terminal đã bị khóa', th: 'เทอร์มินัลถูกล็อก', fa: 'ترمینال قفل است' },
    'PROXY CHECKER': { bn: 'প্রক্সি চেকার', hi: 'प्रॉक्सी चेकर', ar: 'فاحص البروكسي', ur: 'پراکسی چیکر', id: 'PEMERIKSA PROXY', es: 'COMPROBADOR PROXY', fr: 'VÉRIFICATEUR PROXY', de: 'PROXY-PRÜFER', tr: 'PROXY DENETLEYİCİ', ru: 'ПРОВЕРКА ПРОКСИ', zh: '代理检测器', pt: 'VERIFICADOR PROXY', ja: 'プロキシチェック', ko: '프록시 검사기', vi: 'KIỂM TRA PROXY', th: 'ตัวตรวจสอบพร็อกซี', fa: 'بررسی پروکسی' },
    'Protocol Mode': { bn: 'প্রোটোকল মোড', hi: 'प्रोटोकॉल मोड', ar: 'وضع البروتوكول', ur: 'پروٹوکول موڈ', id: 'Mode Protokol', es: 'Modo Protocolo', fr: 'Mode Protocole', de: 'Protokoll-Modus', tr: 'Protokol Modu', ru: 'Режим протокола', zh: '协议模式', pt: 'Modo de Protocolo', ja: 'プロトコルモード', ko: '프로토콜 모드', vi: 'Chế độ giao thức', th: 'โหมดโปรโตคอล', fa: 'حالت پروتکل' },
    'Measure MB Speed': { bn: 'MB ও স্পিড যাচাই করুন', hi: 'MB और स्पीड जांचें', ar: 'قياس السرعة والميجابايت', ur: 'MB اور رفتار جانچیں', id: 'Ukur Kecepatan MB', es: 'Medir Velocidad MB', fr: 'Mesurer Débit Mo', de: 'MB-Tempo messen', tr: 'MB Hızını Ölç', ru: 'Измерить скорость и МБ', zh: '测试速度和流量 MB', pt: 'Medir Velocidade MB', ja: 'MB速度を測定', ko: 'MB 속도 측정', vi: 'Đo tốc độ & MB', th: 'วัดความเร็ว MB', fa: 'سنجش سرعت و مگابایت' },
    'Check Proxy': { bn: 'প্রক্সি চেক করুন', hi: 'प्रॉक्सी जांचें', ar: 'فحص البروكسي', ur: 'پراکسی چیک کریں', id: 'Periksa Proxy', es: 'Verificar Proxy', fr: 'Tester le Proxy', de: 'Proxy prüfen', tr: 'Proxy Kontrol Et', ru: 'Проверить прокси', zh: '检测代理', pt: 'Verificar Proxy', ja: 'プロキシを確認', ko: '프록시 확인', vi: 'Kiểm tra Proxy', th: 'ตรวจสอบพร็อกซี', fa: 'بررسی پروکسی' },
    'Paste': { bn: 'পেস্ট', hi: 'पेस्ट', ar: 'لصق', ur: 'پیسٹ', id: 'Tempel', es: 'Pegar', fr: 'Coller', de: 'Einfügen', tr: 'Yapıştır', ru: 'Вставить', zh: '粘贴', pt: 'Colar', ja: '貼り付け', ko: '붙여넣기', vi: 'Dán', th: 'วาง', fa: 'چسباندن' },
    'Mark all read': { bn: 'সব পঠিত চিহ্নিত করুন', hi: 'सभी को पढ़ा हुआ चिह्नित करें', ar: 'تحديد الكل كمقروء', ur: 'سب کو پڑھا ہوا نشان زد کریں', id: 'Tandai semua dibaca', es: 'Marcar todo leído', fr: 'Tout marquer lu', de: 'Alle als gelesen', tr: 'Tümünü okundu say', ru: 'Отметить всё прочитанным', zh: '全部标为已读', pt: 'Marcar tudo lido', ja: 'すべて既読にする', ko: '모두 읽음 표시', vi: 'Đánh dấu đã đọc', th: 'ทำเครื่องหมายว่าอ่านแล้ว', fa: 'علامت‌گذاری همه بعنوان خوانده‌شده' },
    'CRYPTO PAYMENTS': { bn: 'ক্রিপ্টো পেমেন্ট', hi: 'क्रिप्टो भुगतान', ar: 'مدفوعات العملات المشفرة', ur: 'کرپٹو ادائیگیاں', id: 'PEMBAYARAN KRIPTO', es: 'PAGOS CRIPTO', fr: 'PAIEMENTS CRYPTO', de: 'KRYPTO-ZAHLUNGEN', tr: 'KRİPTO ÖDEMELER', ru: 'КРИПТО-ПЛАТЕЖИ', zh: '加密货币支付', pt: 'PAGAMENTOS CRIPTO', ja: '暗号資産決済', ko: '암호화폐 결제', vi: 'THANH TOÁN CRYPTO', th: 'การชำระเงินคริปโต', fa: 'پرداخت‌های کریپتو' },
    'Local Mobile Banking': { bn: 'লোকাল মোবাইল ব্যাংকিং', hi: 'लोकल मोबाइल बैंकिंग', ar: 'الخدمات المصرفية المحلية', ur: 'لوکل موبائل بینکنگ', id: 'Mobile Banking Lokal', es: 'Banca Móvil Local', fr: 'Banque Mobile Locale', de: 'Lokales Mobile-Banking', tr: 'Yerel Mobil Bankacılık', ru: 'Локальный банкинг', zh: '本地移动银行', pt: 'Banco Móvel Local', ja: 'ローカル銀行決済', ko: '로컬 모바일 뱅킹', vi: 'Ngân hàng nội địa', th: 'โมบายแบงก์กิ้งท้องถิ่น', fa: 'بانکداری موبایل محلی' },
    'Local Payment Method': { bn: 'লোকাল পেমেন্ট মেথড', hi: 'लोकल भुगतान विधि', ar: 'طريقة الدفع المحلية', ur: 'لوکل ادائیگی کا طریقہ', id: 'Metode Pembayaran Lokal', es: 'Método de Pago Local', fr: 'Méthode Locale', de: 'Lokale Zahlungsmethode', tr: 'Yerel Ödeme Yöntemi', ru: 'Локальный способ оплаты', zh: '本地支付方式', pt: 'Método de Pagamento Local', ja: 'ローカル決済方法', ko: '로컬 결제 수단', vi: 'Phương thức nội địa', th: 'วิธีชำระเงินท้องถิ่น', fa: 'روش پرداخت محلی' },
    'Select Exchange/Wallet': { bn: 'এক্সচেঞ্জ / ওয়ালেট বেছে নিন', hi: 'एक्सचेंज / वॉलेट चुनें', ar: 'اختر المنصة / المحفظة', ur: 'ایکسچینج / والیٹ منتخب کریں', id: 'Pilih Bursa / Dompet', es: 'Seleccionar Wallet', fr: 'Choisir Portefeuille', de: 'Wallet wählen', tr: 'Borsa / Cüzdan Seç', ru: 'Выберите кошелёк', zh: '选择交易所/钱包', pt: 'Selecionar Carteira', ja: 'ウォレットを選択', ko: '거래소 / 지갑 선택', vi: 'Chọn Sàn / Ví', th: 'เลือกกระเป๋าเงิน', fa: 'انتخاب صرافی / کیف پول' },
    'Recent Deposits': { bn: 'সাম্প্রতিক ডিপোজিট', hi: 'हाल के डिपॉज़िट', ar: 'الإيداعات الأخيرة', ur: 'حالیہ ڈپازٹس', id: 'Deposit Terbaru', es: 'Depósitos Recientes', fr: 'Dépôts Récents', de: 'Letzte Einzahlungen', tr: 'Son Yatırımlar', ru: 'Недавние депозиты', zh: '最近充值', pt: 'Depósitos Recentes', ja: '最近の入金', ko: '최근 입금 내역', vi: 'Nạp tiền gần đây', th: 'รายการฝากล่าสุด', fa: 'واریزهای اخیر' },
    'Weekly': { bn: 'সাপ্তাহিক', hi: 'साप्ताहिक', ar: 'أسبوعي', ur: 'ہفتہ وار', id: 'Mingguan', es: 'Semanal', fr: 'Hebdo', de: 'Wöchentlich', tr: 'Haftalık', ru: 'За неделю', zh: '每周', pt: 'Semanal', ja: '週間', ko: '주간', vi: 'Hàng tuần', th: 'รายสัปดาห์', fa: 'هفتگی' },
    'Monthly': { bn: 'মাসিক', hi: 'मासिक', ar: 'شهري', ur: 'ماہانہ', id: 'Bulanan', es: 'Mensual', fr: 'Mensuel', de: 'Monatlich', tr: 'Aylık', ru: 'За месяц', zh: '每月', pt: 'Mensal', ja: '月間', ko: '월간', vi: 'Hàng tháng', th: 'รายเดือน', fa: 'ماهانه' },
    'Your Rank': { bn: 'আপনার র‍্যাংক', hi: 'आपकी रैंक', ar: 'ترتيبك', ur: 'آپ کا رینک', id: 'Peringkat Anda', es: 'Tu Rango', fr: 'Votre Rang', de: 'Dein Rang', tr: 'Sıralaman', ru: 'Ваш ранг', zh: '你的排名', pt: 'Seu Rank', ja: 'あなたの順位', ko: '내 순위', vi: 'Hạng của bạn', th: 'อันดับของคุณ', fa: 'رتبه شما' },
    '2FA Live': { bn: 'টু-এফএ লাইভ', hi: '2FA लाइव', ar: '2FA مباشر', ur: '2FA لائیو', id: '2FA Langsung', es: '2FA En Vivo', fr: '2FA En Direct', de: '2FA Live', tr: '2FA Canlı', ru: '2FA Онлайн', zh: '2FA 实时验证', pt: '2FA Ao Vivo', ja: '2FAライブ', ko: '2FA 라이브', vi: '2FA Trực tiếp', th: '2FA สด', fa: '2FA زنده' },
    'RECENT TRANSACTIONS': { bn: 'সাম্প্রতিক লেনদেন', hi: 'हाल के लेनदेन', ar: 'المعاملات الأخيرة', ur: 'حالیہ لین دین', id: 'TRANSAKSI TERBARU', es: 'TRANSACCIONES RECIENTES', fr: 'TRANSACTIONS RÉCENTES', de: 'LETZTE TRANSAKTIONEN', tr: 'SON İŞLEMLER', ru: 'НЕДАВНИЕ ТРАНЗАКЦИИ', zh: '最近交易记录', pt: 'TRANSAÇÕES RECENTES', ja: '最近の取引', ko: '최근 거래 내역', vi: 'GIAO DỊCH GẦN ĐÂY', th: 'ธุรกรรมล่าสุด', fa: 'تراکنش‌های اخیر' },
    'Run Check': { bn: 'চেক শুরু করুন', hi: 'जांच चलाएं', ar: 'بدء الفحص', ur: 'چیک شروع کریں', id: 'Jalankan Cek', es: 'Iniciar Chequeo', fr: 'Lancer Test', de: 'Prüfung starten', tr: 'Kontrolü Başlat', ru: 'Проверить', zh: '开始检测', pt: 'Iniciar Teste', ja: 'チェック開始', ko: '검사 실행', vi: 'Chạy kiểm tra', th: 'เริ่มตรวจสอบ', fa: 'شروع بررسی' },
    'Copy Live': { bn: 'লাইভ কপি', hi: 'लाइव कॉपी', ar: 'نسخ الشغال', ur: 'لائیو کاپی', id: 'Salin Aktif', es: 'Copiar Activos', fr: 'Copier Actifs', de: 'Aktive kopieren', tr: 'Aktifleri Kopyala', ru: 'Копировать живые', zh: '复制可用代理', pt: 'Copiar Ativos', ja: '有効をコピー', ko: '정상 프록시 복사', vi: 'Sao chép Live', th: 'คัดลอกที่ใช้ได้', fa: 'کپی سالم‌ها' }
  };

  function findLangMeta(code) {
    var norm = String(code || '').toLowerCase().split(/[-_]/)[0];
    for (var i = 0; i < LANGUAGES.length; i++) {
      if (LANGUAGES[i].code === norm) return LANGUAGES[i];
    }
    return null;
  }

  function detectInitialLang() {
    try {
      var saved = localStorage.getItem(STORAGE_KEY);
      if (saved && findLangMeta(saved)) return findLangMeta(saved).code;
    } catch (_e) {}
    return 'en';
  }

  var currentLang = detectInitialLang();
  var observer = null;
  var scanTimer = null;
  var isApplying = false;

  var SKIP_TAGS = {
    SCRIPT: 1, STYLE: 1, NOSCRIPT: 1, CODE: 1, PRE: 1, TEXTAREA: 1,
    SELECT: 1, OPTION: 1, SVG: 1, CANVAS: 1, VIDEO: 1, AUDIO: 1
  };

  function shouldSkipElement(el) {
    if (!el || el.nodeType !== 1) return true;
    if (SKIP_TAGS[el.tagName]) return true;
    if (el.hasAttribute && (el.hasAttribute('data-no-i18n') || el.isContentEditable)) return true;
    var cls = typeof el.className === 'string' ? el.className : '';
    if (cls && (
      cls.indexOf('wt-screen') !== -1 ||
      cls.indexOf('ct-screen') !== -1 ||
      cls.indexOf('mono-code') !== -1 ||
      cls.indexOf('cred-box') !== -1 ||
      cls.indexOf('ai-tool-chip') !== -1
    )) return true;
    return false;
  }

  function translateTextValue(raw, lang) {
    if (!raw || lang === 'en') return raw;
    var leading = raw.match(/^\s*/)[0];
    var trailing = raw.match(/\s*$/)[0];
    var core = raw.trim();
    if (!core || core.length > 180) return raw;
    // Direct lookup
    var entry = DICT[core];
    if (entry && entry[lang]) {
      return leading + entry[lang] + trailing;
    }
    // Strip leading font-awesome spaces or trailing colon if needed
    if (core.endsWith(':')) {
      var stem = core.slice(0, -1).trim();
      var stemEntry = DICT[stem];
      if (stemEntry && stemEntry[lang]) {
        return leading + stemEntry[lang] + ':' + trailing;
      }
    }
    return raw;
  }

  function processElement(root, lang) {
    if (!root) return;
    var walker = document.createTreeWalker(
      root,
      NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT,
      {
        acceptNode: function (node) {
          if (node.nodeType === 1) {
            return shouldSkipElement(node) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT;
          }
          if (node.nodeType === 3) {
            if (!node.parentElement || shouldSkipElement(node.parentElement)) {
              return NodeFilter.FILTER_REJECT;
            }
            return NodeFilter.FILTER_ACCEPT;
          }
          return NodeFilter.FILTER_SKIP;
        }
      }
    );

    var node;
    var ATTRS = ['placeholder', 'title', 'aria-label'];
    while ((node = walker.nextNode())) {
      if (node.nodeType === 3) {
        if (node.__i18nOrig === undefined) {
          node.__i18nOrig = node.nodeValue;
        }
        var target = lang === 'en' ? node.__i18nOrig : translateTextValue(node.__i18nOrig, lang);
        if (node.nodeValue !== target) {
          node.nodeValue = target;
        }
      } else if (node.nodeType === 1) {
        for (var i = 0; i < ATTRS.length; i++) {
          var attr = ATTRS[i];
          if (!node.hasAttribute(attr)) continue;
          if (!node.__i18nAttrs) node.__i18nAttrs = {};
          if (node.__i18nAttrs[attr] === undefined) {
            node.__i18nAttrs[attr] = node.getAttribute(attr);
          }
          var origVal = node.__i18nAttrs[attr];
          var nextVal = lang === 'en' ? origVal : translateTextValue(origVal, lang);
          if (node.getAttribute(attr) !== nextVal) {
            node.setAttribute(attr, nextVal);
          }
        }
      }
    }
  }

  function syncSelectors(lang) {
    var selects = document.querySelectorAll('select[data-autostore-lang]');
    for (var i = 0; i < selects.length; i++) {
      var sel = selects[i];
      if (!sel.options.length) {
        var html = '';
        for (var j = 0; j < LANGUAGES.length; j++) {
          var item = LANGUAGES[j];
          html += '<option value="' + item.code + '">' + item.native + ' (' + item.code.toUpperCase() + ')</option>';
        }
        sel.innerHTML = html;
      }
      if (sel.value !== lang) sel.value = lang;
    }
  }

  function applyLanguage(lang, persist) {
    var meta = findLangMeta(lang) || LANGUAGES[0];
    currentLang = meta.code;
    if (persist !== false) {
      try {
        localStorage.setItem(STORAGE_KEY, currentLang);
        localStorage.setItem(AI_LANG_KEY, meta.speech);
      } catch (_e) {}
    }

    document.documentElement.setAttribute('lang', currentLang);
    document.documentElement.setAttribute('dir', meta.dir || 'ltr');
    syncSelectors(currentLang);

    if (isApplying) return;
    isApplying = true;
    try {
      if (document.body) {
        processElement(document.body, currentLang);
      }
    } finally {
      isApplying = false;
    }

    try {
      window.dispatchEvent(new CustomEvent('autostore:langchange', {
        detail: { lang: currentLang, speechLang: meta.speech, dir: meta.dir, native: meta.native }
      }));
    } catch (_evErr) {}
  }

  function startObserver() {
    if (observer || !document.body || typeof MutationObserver === 'undefined') return;
    observer = new MutationObserver(function () {
      if (isApplying || currentLang === 'en') return;
      clearTimeout(scanTimer);
      scanTimer = setTimeout(function () {
        applyLanguage(currentLang, false);
      }, 80);
    });
    observer.observe(document.body, {
      childList: true,
      subtree: true
    });
  }

  function bindSelectors() {
    var selects = document.querySelectorAll('select[data-autostore-lang]');
    for (var i = 0; i < selects.length; i++) {
      var sel = selects[i];
      if (sel.__i18nBound) continue;
      sel.__i18nBound = true;
      sel.addEventListener('change', function (e) {
        applyLanguage(e.target.value, true);
      });
    }
    syncSelectors(currentLang);
  }

  function boot() {
    bindSelectors();
    applyLanguage(currentLang, false);
    startObserver();
  }

  window.AutoStoreI18n = {
    languages: LANGUAGES,
    getLanguage: function () { return currentLang; },
    setLanguage: function (code) { applyLanguage(code, true); },
    refresh: function () {
      bindSelectors();
      applyLanguage(currentLang, false);
    },
    t: function (text) { return translateTextValue(String(text || ''), currentLang); }
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot, { once: true });
  } else {
    boot();
  }
})();
