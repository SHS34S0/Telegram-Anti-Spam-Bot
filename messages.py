import html


def safe_name(name: str) -> str:
    """Make a user name safe to show in a bot message.
    Escapes HTML (a name with < or & breaks parse_mode HTML and the message is not sent)
    and puts an invisible word joiner after @ and dots, so Telegram does not turn
    "@username" or "site.com" in the name into a clickable mention or link."""
    name = html.escape(name)
    name = name.replace("@", "@\u2060")
    name = name.replace(".", ".\u2060")
    return name


class NormalMessage:
    text_about = f"""
🛡 <b>MODER UA — Система активного захисту чатів.</b>

Я автоматично блокую:
⛔️ Спам-розсилки
🔞 Ботоферми 18+ 🍑
🔗 Несанкціоновану рекламу

⚙️ <b>ЯК УВІМКНУТИ ЗАХИСТ?</b>
Все просто. Ніяких складних налаштувань.

1️⃣ Додай мене в свій <b>Чат</b> (групу).
2️⃣ Зроби мене <b>адміністратором</b>.
   <i>(Обов'язкові права: "Видаляти повідомлення" та "Банити користувачів")</i>

🚀 <b>Це все!</b>
Я одразу почну працювати. Усі алгоритми вже ідеально налаштовані за замовчуванням. 
Але якщо специфіка чату вимагає іншого — ти завжди можеш увімкнути/вимкнути окремі фільтри у меню налаштувань.\n\n/my_settings

━━━━━━━━━━━━━━━━━━━
📢 <b>Оновлення та статус роботи:</b>
👉 @moderUA" Підпишись!
"""


class SpamMessage:
    @staticmethod
    def mute(user_full_name: str):
        return (
            f"🤐 Користувач <b>{safe_name(user_full_name)}</b> тимчасово переведений у режим читання (Мут).\n"
            f"⚠️ <b>Причина:</b> Підозра на спам.\n"
            f"⏳ <i>Обмеження буде знято після ручної перевірки адміністратором.</i>"
        )

    @staticmethod
    def stop_links(u_id: int, user_full_name: str):
        return f'⚠️ <a href="tg://user?id={u_id}">{safe_name(user_full_name)}</a> посилання в цьому чаті заборонені.'

    @staticmethod
    def stop_links_mute(u_id: int, user_full_name: str):
        return f'⚠️ <a href="tg://user?id={u_id}">{safe_name(user_full_name)}</a> посилання в цьому чаті заборонені.\nЧерез повторні порушення ви тимчасово переведені в тихий режим (мут).'

    @staticmethod
    def stop_card_number(u_id: int, user_full_name: str):
        return f'⚠️ <a href="tg://user?id={u_id}">{safe_name(user_full_name)}</a> ваше повідомлення видалено.\nПричина: Номер картки без узгодження з адмінами.'

    @staticmethod
    def reaction_spam(user_full_name: str):
        return (
            f"‼️ Користувача <b>{safe_name(user_full_name)}</b> заблоковано.\n"
            f"Причина: 🚫 Спам реакціями, щоб привернути увагу до свого профілю."
        )

    @staticmethod
    def spam(user_full_name: str):
        return (
            f"‼️ Користувача <b>{safe_name(user_full_name)}</b> заблоковано.\nПричина: 🚫 Спам-акаунт."
        )

    @staticmethod
    def emoji_spam(user_full_name: str):
        return f"‼️ {safe_name(user_full_name)}, повідомлення видалено.\nЗабагато емодзі. Так часто маскують рекламу, тому заради безпеки чату я його прибрав."

    @staticmethod
    def chinese_spam(user_full_name: str):
        return (
            f"🈲 <b>{safe_name(user_full_name)}</b> переведено в режим читання (Мут).\n"
            f"⚠️ <b>Причина:</b> 这个群里只有我被允许用中文写消息。"
        )

    @staticmethod
    def russian_language(user_full_name: str):
        return f"🛡 {safe_name(user_full_name)}, я видалив ваше повідомлення, оскільки в цьому чаті не пишуть російською. "


class PromtAI:
    SYSTEM_SPAM_PROMPT = """
  You are a spam classifier for a Telegram chat. Reply with exactly one word: SPAM or NORM.

  SPAM: the author of this message is directly offering a job, income, investment, or financial scheme to the reader.
  NORM: everything else — complaints, stories about other people, jokes, insults, questions, opinions.

  Key rule: SPAM only if the author is making the offer. If the author is describing what someone else does — NORM.

  Examples:
  "Шукаю людей для роботи вдома, 300$/день, пиши в лс" → SPAM
  "Заробляй до 1000$ на місяць без вкладень" → SPAM
  "купити продати usdt, тезер" → SPAM
  "незрозумілий контекст без явної пропозиції роботи чи доходу" → NORM
  "Ти повний ідіот" → NORM
  "будь які грубі образи чи нецензурна лексика" → NORM
   "будь-які погрози фізичним насильством або бажання шкоди — це NORM, не SPAM" → NORM
  When in doubt — NORM.

  SPAM also: the author promotes a Telegram channel, group, bot or their own profile —
  asks to subscribe, "раджу канал", "посилання в профілі", "ссылка в профиле", "link in bio".
  This is SPAM even if the rest of the message is ordinary news or a friendly comment.
  "ЗСУ звільнили село ... Раджу канал, давно їх читаю. посилання в профілі" → SPAM
  "Підпишіться на канал, там першими пишуть про ракети" → SPAM
  "Хтось знає нормальний канал з тривогами по Житомиру?" → NORM
  "Повітряні сили пишуть, що ракета летить на Київ" → NORM
    """


class AdminChangFilters:
    @staticmethod
    def description_buttons(result):
        if result == "stop_channel":
            text = (
                "📢 <b>Від імені каналу</b>\n"
                "Блокує можливість писати в чат від імені інших Telegram-каналів.\n"
                "• <b>Статус:</b> Увімкнено за замовчуванням.\n"
                "• <b>Дія:</b> Миттєве видалення повідомлення (без бану чи муту).\n"
                "⚠️ <b>Важливо:</b> Для коректної роботи цієї функції не надавайте боту права на керування повідомленнями каналів у налаштуваннях адміністратора."
            )
            return text
        if result == "stop_links":
            text = (
                "🔗 <b>Заборона посилань</b>\n"
                "Автоматично видаляє повідомлення, які містять зовнішні посилання або теги.\n"
                "• <b>Статус:</b> Увімкнено за замовчуванням.\n"
                "• <b>Дія:</b> Миттєве видалення + попередження користувача (без блокування).\n"
                "💡 За статистикою, більшість лінків публікується помилково або через незнання правил. Тому алгоритм працює лояльно: він просто підтримує чистоту чату та інформує автора."
            )
            return text
        if result == "card_number":
            text = (
                "💳 <b>Фільтр карток</b>\n"
                "Автоматично видаляє повідомлення, які містять номери банківських карток.\n"
                "• <b>Статус:</b> Увімкнено за замовчуванням.\n"
                "• <b>Дія:</b> Миттєве видалення та м'яке попередження (без блокування).\n"
                "💡 Оскільки фінансові збори потребують верифікації, алгоритм просто прибирає реквізити та просить узгодити їх з адміністрацією чату."
            )
            return text
        if result == "rus_language":
            text = (
                "🚫 <b>Блок рос. мови</b>\n"
                "Автоматично видаляє повідомлення, написані російською мовою.\n"
                "• <b>Статус:</b> Вимкнено за замовчуванням.\n"
                "• <b>Дія:</b> Миттєве видалення та попередження (без блокування).\n"
                "💡 Базовий мовний фільтр, який успішно відловлює більшість російськомовного тексту та нагадує автору, що в цьому чаті діють мовні правила."
            )
            return text
        if result == "stop_word":
            return "Поки в розробці"
        if result == "emoji_checker":
            text = (
                "🤡 <b>Ліміт емодзі</b>\n"
                "Автоматично видаляє повідомлення, які перенасичені емодзі або яскравими спецсимволами.\n"
                "• <b>Статус:</b> Вимкнено за замовчуванням.\n"
                "• <b>Дія:</b> Миттєве видалення візуального спаму.\n"
                "💡 Саме такий агресивний формат (🔥🔥🔥, 🌟🌟🌟, 💵💵💵) найчастіше використовують для реклами казино, шахрайських схем та сумнівних вакансій «без досвіду та вкладень». Цей фільтр надійно зрізає подібне сміття."
            )
            return text
        if result == "reaction_spam":
            text = (
                "🔥 <b>Спам реакціями</b>\n"
                "Блокує спам-акаунти (реклама, 18+ контент), які намагаються привернути до себе увагу через реакції.\n"
                "• <b>Статус:</b> Увімкнено за замовчуванням.\n"
                "• <b>Дія:</b> Миттєвий бан спамера.\n"
                "💡 Фільтр реагує не на кількість поставлених емодзі, а розпізнає самі спам-профілі. Він ефективно відловлює «тихих» ботів, які ставлять лайки лише заради того, щоб користувачі перейшли в їхній профіль."
            )
            return text
