import requests
from bs4 import BeautifulSoup
import asyncio
import sqlite3
from datetime import datetime, timedelta
import logging
import hashlib
from urllib.parse import urljoin, urlparse
from telegram import Bot
from telegram.error import TelegramError
import re
import os

# Настройка логирования
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# Конфигурация
class Config:
    TELEGRAM_BOT_TOKEN = '8370341987:AAG9AOidZNMdm695qZ7qjCvKiNCtGmMXysc'
    TELEGRAM_CHANNEL_ID = '@barnaulnewss'
    KATUN24_NEWS_URL = 'https://katun24.ru/k24-news'
    CHECK_INTERVAL = 300  # 5 минут между проверками
    MAX_NEWS_AGE_HOURS = 24  # Не отправлять новости старше 24 часов
    MAX_NEWS_TO_SEND = 5  # Максимальное количество новостей за одну проверку
    SEND_DELAY = 60  # Задержка между отправкой новостей в секунды
    
    # Специальные дефолтные изображения, которые нужно пропускать
    DEFAULT_K24_IMAGES = [
        'default_k24.jpg.webp',
        'default_k24.jpg',
        'default-k24.jpg',
        'default_k24.webp'
    ]

def setup_database():
    """Настройка базы данных SQLite"""
    conn = sqlite3.connect('news.db', check_same_thread=False)
    cursor = conn.cursor()
    
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS posted_news (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT,
            link TEXT UNIQUE,
            pub_date TEXT,
            content_hash TEXT,
            photo_url TEXT,
            has_default_k24_image BOOLEAN DEFAULT 0,
            posted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(link, content_hash)
        )
    ''')
    
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_link ON posted_news(link)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_hash ON posted_news(content_hash)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_posted_at ON posted_news(posted_at)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_title_date ON posted_news(title, pub_date)')
    
    conn.commit()
    return conn

def normalize_text(text):
    """Нормализация текста для создания хеша"""
    if not text:
        return ""
    
    # Убираем лишние пробелы и переносы строк
    text = re.sub(r'\s+', ' ', text)
    
    # Убираем HTML теги и специальные символы
    text = re.sub(r'<[^>]+>', '', text)
    text = re.sub(r'[^\w\s.,!?;:-]', '', text)
    
    # Приводим к нижнему регистру
    text = text.lower().strip()
    
    return text

def generate_content_hash(title, raw_content):
    """Генерация устойчивого хеша для определения дубликатов"""
    # Нормализуем текст перед созданием хеша
    normalized_title = normalize_text(title)
    normalized_content = normalize_text(raw_content)
    
    # Используем только первые 500 символов контента для хеша
    # чтобы избежать проблем с разным форматированием
    text_for_hash = f"{normalized_title} {normalized_content[:500]}"
    return hashlib.md5(text_for_hash.encode()).hexdigest()

def parse_news_date(date_str):
    """Парсинг даты из строки формата Katun24"""
    if not date_str:
        return None
    
    try:
        # Пример: "17 января 2026 / 18:37"
        date_part = date_str.split('/')[0].strip()
        
        months_ru = {
            'января': 1, 'февраля': 2, 'марта': 3,
            'апреля': 4, 'мая': 5, 'июня': 6,
            'июля': 7, 'августа': 8, 'сентября': 9,
            'октября': 10, 'ноября': 11, 'декабря': 12
        }
        
        parts = date_part.split()
        if len(parts) >= 3:
            day = int(parts[0])
            month_ru = parts[1]
            year = int(parts[2])
            
            if month_ru in months_ru:
                month = months_ru[month_ru]
                
                # Время
                hour = minute = 0
                if '/' in date_str and len(date_str.split('/')) > 1:
                    time_part = date_str.split('/')[1].strip()
                    if ':' in time_part:
                        time_parts = time_part.split(':')
                        hour = int(time_parts[0])
                        minute = int(time_parts[1]) if len(time_parts) > 1 else 0
                
                return datetime(year, month, day, hour, minute)
    except Exception as e:
        logger.debug(f"Ошибка парсинга даты '{date_str}': {e}")
    
    return None

def is_default_k24_image(url):
    """Проверяет, является ли изображение дефолтным default_k24"""
    if not url:
        return False
    
    url_lower = url.lower()
    
    # Проверяем наличие default_k24 в URL
    for default_image in Config.DEFAULT_K24_IMAGES:
        if default_image in url_lower:
            logger.debug(f"Найдено дефолтное изображение K24: {url[:100]}...")
            return True
    
    # Также проверяем стандартные пути
    if '/default_images/' in url_lower and 'k24' in url_lower:
        return True
    
    return False

def format_content_with_lists(content_parts, max_length=4000):
    """Форматирование текста с сохранением списков и абзацев"""
    if not content_parts:
        return ""
    
    formatted_text = ""
    in_list = False
    last_was_list_item = False
    
    for i, part in enumerate(content_parts):
        if not part:
            continue
            
        # Определяем, является ли часть элементом списка
        is_list_item = part.startswith('• ') or re.match(r'^\d+\.\s', part)
        
        # Если предыдущая часть была элементом списка, а текущая нет - завершаем список
        if last_was_list_item and not is_list_item:
            formatted_text += "\n"
            in_list = False
        
        # Если текущая часть - элемент списка
        if is_list_item:
            if not in_list:
                formatted_text += "\n"
                in_list = True
            
            # Добавляем элемент списка с отступом
            formatted_text += part + "\n"
            last_was_list_item = True
            
        else:
            # Обычный текст
            if i > 0 and formatted_text and not formatted_text.endswith('\n\n'):
                formatted_text += "\n\n"
            
            # Добавляем заголовок с переносом строки до и после
            if part.startswith('<b>') and part.endswith('</b>'):
                if i > 0:
                    formatted_text += "\n"
                formatted_text += part + "\n"
            else:
                formatted_text += part
            
            last_was_list_item = False
            in_list = False
    
    # Убираем лишние переносы строк в начале и конце
    formatted_text = formatted_text.strip()
    
    # Ограничиваем общую длину
    if len(formatted_text) > max_length:
        formatted_text = formatted_text[:max_length-3] + "..."
    
    return formatted_text

def get_all_fresh_news():
    """Получение всех свежих новостей с главной страницы"""
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
    }
    
    try:
        logger.info(f"Запрос к главной странице: {Config.KATUN24_NEWS_URL}")
        response = requests.get(Config.KATUN24_NEWS_URL, headers=headers, timeout=15)
        response.raise_for_status()
        
        soup = BeautifulSoup(response.content, 'html.parser')
        news_items = []
        
        # Ищем все новости на главной странице
        news_elements = soup.find_all('div', class_='news--page__item')
        logger.info(f"Найдено новостей на главной: {len(news_elements)}")
        
        for element in news_elements[:20]:  # Берем больше для фильтрации
            try:
                # Заголовок
                title_elem = element.find('div', class_='news--page__title')
                if not title_elem:
                    continue
                
                title = title_elem.get_text(strip=True)
                if not title or len(title) < 10:
                    continue
                
                # Ссылка
                link_elem = title_elem.find('a', href=True)
                if not link_elem:
                    continue
                
                link = link_elem['href']
                if not link.startswith('http'):
                    link = urljoin(Config.KATUN24_NEWS_URL, link)
                
                # Дата
                date_elem = element.find('div', class_='news--page__date')
                pub_date = date_elem.get_text(strip=True) if date_elem else ""
                
                # Категория
                category_elem = element.find('div', class_='news--page__section')
                category = category_elem.get_text(strip=True) if category_elem else ""
                
                # Изображение
                img_elem = element.find('img', src=True)
                photo_url = None
                
                if img_elem and 'src' in img_elem.attrs:
                    photo_url = img_elem['src']
                    if not photo_url.startswith('http'):
                        photo_url = urljoin(Config.KATUN24_NEWS_URL, photo_url)
                
                # Парсим дату для фильтрации
                parsed_date = parse_news_date(pub_date)
                
                news_items.append({
                    'title': title,
                    'link': link,
                    'pub_date': pub_date,
                    'parsed_date': parsed_date,
                    'category': category,
                    'photo_url': photo_url
                })
                
            except Exception as e:
                logger.debug(f"Ошибка обработки элемента: {e}")
                continue
        
        # Фильтруем по дате (только свежие новости)
        cutoff_time = datetime.now() - timedelta(hours=Config.MAX_NEWS_AGE_HOURS)
        fresh_news = []
        
        for news in news_items:
            if news['parsed_date'] and news['parsed_date'] > cutoff_time:
                fresh_news.append(news)
            elif not news['parsed_date']:
                fresh_news.append(news)
        
        # Сортируем по дате (новые первыми)
        fresh_news.sort(key=lambda x: x['parsed_date'] or datetime.now(), reverse=True)
        
        logger.info(f"Свежих новостей (моложе {Config.MAX_NEWS_AGE_HOURS} часов): {len(fresh_news)}")
        
        return fresh_news[:Config.MAX_NEWS_TO_SEND * 2]  # Берем в 2 раза больше для парсинга
        
    except Exception as e:
        logger.error(f"Ошибка получения новостей: {e}")
        return []

def parse_full_news(news_url, main_page_photo_url=None):
    """Парсинг полной новости по ссылке с сохранением форматирования"""
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
    }
    
    try:
        logger.info(f"Парсинг полной новости: {news_url}")
        response = requests.get(news_url, headers=headers, timeout=15)
        response.raise_for_status()
        
        soup = BeautifulSoup(response.content, 'html.parser')
        
        # Заголовок
        title_elem = soup.find('h1')
        if not title_elem:
            title_elem = soup.find('div', class_=lambda x: x and 'title' in str(x).lower())
        
        title = title_elem.get_text(strip=True) if title_elem else ""
        
        # --- ПОИСК ФОТОГРАФИЙ НОВОСТИ ---
        photo_url = None
        has_default_k24 = False
        
        # Сначала проверяем фото с главной страницы
        if main_page_photo_url:
            # Проверяем, не дефолтное ли это K24 изображение
            if is_default_k24_image(main_page_photo_url):
                has_default_k24 = True
                logger.debug(f"Главное фото - дефолтное K24: {main_page_photo_url[:100]}...")
            else:
                photo_url = main_page_photo_url
                logger.debug(f"Используем фото с главной: {photo_url[:100]}...")
        
        # Если фото с главной дефолтное K24 или его нет, ищем в статье
        if not photo_url and not has_default_k24:
            # Ищем все изображения в статье
            article_elem = soup.find('article')
            if not article_elem:
                # Ищем другие возможные контейнеры
                article_elem = soup.find('div', class_=lambda x: x and any(word in str(x).lower() for word in ['content', 'text', 'article', 'body']))
            
            if article_elem:
                # Ищем изображения в статье
                images = article_elem.find_all('img', src=True)
                
                # Сначала ищем первое не-дефолтное изображение
                for img in images:
                    src = img.get('src')
                    if not src or src.startswith('data:'):
                        continue
                    
                    # Преобразуем относительный URL в абсолютный
                    if not src.startswith('http'):
                        src = urljoin(news_url, src)
                    
                    # Проверяем, не дефолтное ли это K24 изображение
                    if is_default_k24_image(src):
                        has_default_k24 = True
                        logger.debug(f"Найдено дефолтное K24 изображение в статье: {src[:100]}...")
                        continue
                    
                    # Используем первое найденное не-дефолтное изображение
                    photo_url = src
                    logger.debug(f"Найдено фото в статье: {photo_url[:100]}...")
                    break
        
        # Если не нашли фото в статье, пробуем OG и Twitter изображения
        if not photo_url and not has_default_k24:
            # Open Graph изображение
            og_image = soup.find('meta', property='og:image')
            if og_image and og_image.get('content'):
                og_src = og_image['content']
                if not is_default_k24_image(og_src):
                    photo_url = og_src
                    logger.debug(f"Найдено OG изображение: {photo_url[:100]}...")
                else:
                    has_default_k24 = True
                    logger.debug(f"OG изображение - дефолтное K24: {og_src[:100]}...")
        
        if not photo_url and not has_default_k24:
            # Twitter изображение
            twitter_image = soup.find('meta', attrs={'name': 'twitter:image'})
            if twitter_image and twitter_image.get('content'):
                twitter_src = twitter_image['content']
                if not is_default_k24_image(twitter_src):
                    photo_url = twitter_src
                    logger.debug(f"Найдено Twitter изображение: {photo_url[:100]}...")
                else:
                    has_default_k24 = True
                    logger.debug(f"Twitter изображение - дефолтное K24: {twitter_src[:100]}...")
        
        # Если нашли дефолтное K24 изображение, не используем фото вообще
        if has_default_k24:
            logger.info("Найдено дефолтное изображение K24, отправляем без фото")
            photo_url = None
        
        # --- КОНЕЦ ПОИСКА ФОТОГРАФИЙ ---
        
        # --- ПАРСИНГ ТЕКСТА С СОХРАНЕНИЕМ ФОРМАТИРОВАНИЯ ---
        content_text = []
        raw_text_parts = []  # Для генерации хеша
        
        # Ищем основной контент
        content_selectors = [
            'div.article-content',
            'div.content',
            'article',
            'div[itemprop="articleBody"]',
            'div.text',
            'div.node-content',
            'div.post-content',
            'div.entry-content'
        ]
        
        content_elem = None
        for selector in content_selectors:
            content_elem = soup.select_one(selector)
            if content_elem:
                break
        
        if content_elem:
            # Удаляем нежелательные элементы (социальные кнопки, реклама и т.д.)
            for unwanted in content_elem.select('.social-share, .ads, .advertisement, .related-news, script, style, iframe'):
                unwanted.decompose()
            
            # Парсим все текстовые элементы с сохранением структуры
            elements_to_parse = content_elem.find_all(['p', 'div', 'ul', 'ol', 'li', 'br', 'h2', 'h3', 'h4'])
            
            for elem in elements_to_parse:
                # Пропускаем пустые элементы
                if not elem.get_text(strip=True):
                    continue
                
                # Обработка списков
                if elem.name == 'li':
                    # Для элементов списка добавляем маркер
                    text = elem.get_text(strip=True)
                    if text:
                        raw_text_parts.append(text)  # Для хеша
                        # Определяем, есть ли вложенные списки
                        parent_ul = elem.find_parent('ul')
                        parent_ol = elem.find_parent('ol')
                        
                        if parent_ul:
                            # Маркированный список
                            content_text.append(f"• {text}")
                        elif parent_ol:
                            # Нумерованный список
                            # Находим индекс элемента в списке
                            siblings = parent_ol.find_all('li')
                            index = siblings.index(elem) + 1 if elem in siblings else 1
                            content_text.append(f"{index}. {text}")
                
                # Обработка абзацев
                elif elem.name == 'p':
                    text = elem.get_text(strip=True)
                    if text and len(text) > 10:  # Пропускаем очень короткие абзацы
                        raw_text_parts.append(text)  # Для хеша
                        content_text.append(text)
                
                # Обработка заголовков
                elif elem.name in ['h2', 'h3', 'h4']:
                    text = elem.get_text(strip=True)
                    if text:
                        raw_text_parts.append(text)  # Для хеша
                        content_text.append(f"<b>{text}</b>")
                
                # Обработка разрывов строк
                elif elem.name == 'br':
                    # Для последовательных br добавляем пустую строку
                    if content_text and content_text[-1] != "":
                        content_text.append("")
        
        # Если не нашли структурированный контент, используем общий метод
        if not content_text:
            logger.info("Не удалось найти структурированный контент, используем общий парсинг")
            for elem in soup.find_all(['p', 'div']):
                text = elem.get_text(strip=True)
                if len(text) > 50 and len(text) < 2000:
                    raw_text_parts.append(text)  # Для хеша
                    content_text.append(text)
        
        # Форматируем с сохранением абзацев и списков
        content = format_content_with_lists(content_text)
        if len(content) > 2000:
            content = content[:2000] + "..."
        
        # Дата из полной новости
        date_elem = soup.find('time') or soup.find('div', class_=lambda x: x and 'date' in str(x).lower())
        pub_date = date_elem.get_text(strip=True) if date_elem else ""
        
        # Собираем сырой текст для хеша
        raw_content = ' '.join(raw_text_parts)
        
        return {
            'title': title,
            'content': content,
            'photo_url': photo_url,
            'has_default_k24': has_default_k24,
            'full_date': pub_date,
            'raw_content': raw_content
        }
        
    except Exception as e:
        logger.error(f"Ошибка парсинга полной новости {news_url}: {e}", exc_info=True)
        return None

def escape_html(text):
    """Экранирование HTML символов"""
    if not text:
        return ""
    
    return (text
            .replace('&', '&amp;')
            .replace('<', '&lt;')
            .replace('>', '&gt;')
            .replace('"', '&quot;'))

def escape_html_keep_tags(text):
    """Экранирование HTML символов, но оставляет теги <b> и </b>"""
    if not text:
        return ""
    
    # Заменяем <b> и </b> на временные маркеры
    text = text.replace('<b>', '___BOLD_OPEN___')
    text = text.replace('</b>', '___BOLD_CLOSE___')
    
    # Экранируем HTML
    text = (text
            .replace('&', '&amp;')
            .replace('<', '&lt;')
            .replace('>', '&gt;')
            .replace('"', '&quot;'))
    
    # Восстанавливаем теги
    text = text.replace('___BOLD_OPEN___', '<b>')
    text = text.replace('___BOLD_CLOSE___', '</b>')
    
    return text

def truncate_html_text(text, max_length):
    """Обрезает текст, не разрывая HTML теги"""
    if len(text) <= max_length:
        return text
    
    # Находим позицию для обрезки
    pos = max_length
    
    # Ищем последний пробел или конец предложения
    while pos > 0 and text[pos] not in [' ', '.', '!', '?', '\n']:
        pos -= 1
    
    if pos == 0:
        pos = max_length
    
    # Обрезаем и добавляем многоточие
    truncated = text[:pos].strip()
    
    # Убедимся, что все теги закрыты
    open_tags = truncated.count('<b>')
    close_tags = truncated.count('</b>')
    
    if open_tags > close_tags:
        truncated += '</b>'
    
    return truncated + "..."

def format_telegram_caption(news):
    """Форматирование подписи для фото с сохранением форматирования"""
    title = escape_html(news['title'])
    
    # Создаем подпись
    caption = f"<b>{title}</b>\n\n"
    
    # Добавляем текст новости (уже отформатированный с абзацами и списками)
    if news.get('content'):
        # content уже содержит HTML теги для жирного текста
        caption += escape_html_keep_tags(news['content']) + "\n\n"

    # Добавляем категорию если есть
    if news.get('category'):
        caption += f"#<i>{escape_html(news['category'])}</i>"
    
    # Проверяем длину
    if len(caption) > 1024:
        if len(title) < 900:
            available_length = 1024 - len(title) - 50
            # Берем начало контента, не разрывая HTML теги
            content = truncate_html_text(escape_html_keep_tags(news['content']), available_length)
            caption = f"<b>{title}</b>\n\n"
            if news.get('category'):
                caption += f"# <i>{escape_html(news['category'])}</i>\n\n"
            caption += content
        else:
            caption = f"<b>{title[:900]}...</b>"
    
    return caption

def format_telegram_message(news):
    """Форматирование текстового сообщения для Telegram с сохранением форматирования"""
    title = escape_html(news['title'])
    
    # Создаем сообщение
    message = f"<b>{title}</b>\n\n"
    
    # Добавляем текст новости (уже отформатированный)
    if news.get('content'):
        message += escape_html_keep_tags(news['content']) + "\n\n"

    # Добавляем категорию если есть
    if news.get('category'):
        message += f"#<i>{escape_html(news['category'])}</i>"
    
    # Проверяем длину
    if len(message) > 4096:
        available_length = 4096 - len(title) - 100
        if available_length > 500:
            content = truncate_html_text(escape_html_keep_tags(news['content']), available_length)
            message = f"<b>{title}</b>\n\n"
            if news.get('category'):
                message += f"# <i>{escape_html(news['category'])}</i>\n\n"
            message += content
    
    return message

async def send_telegram_news(bot, chat_id, news):
    try:
        # Проверяем, есть ли фото и не является ли оно дефолтным K24
        has_photo = news.get('photo_url') is not None
        has_default_k24 = news.get('has_default_k24', False)
        
        # Отправляем с фото, если есть фото и это не дефолтное K24
        if has_photo and not has_default_k24:
            # Проверяем, доступно ли фото
            try:
                photo_response = requests.head(news['photo_url'], timeout=5)
                if photo_response.status_code == 200:
                    # Отправляем фото с подписью
                    caption = format_telegram_caption(news)
                    
                    await bot.send_photo(
                        chat_id=chat_id,
                        photo=news['photo_url'],
                        caption=caption,
                        parse_mode='HTML'
                    )
                    logger.info(f"✅ Отправлено С ФОТО: {news['title'][:50]}...")
                    return True
                else:
                    logger.warning(f"Фото недоступно (статус {photo_response.status_code}), отправляем без фото")
            except Exception as e:
                logger.warning(f"Ошибка проверки фото, отправляем без фото: {e}")
        
        # Если фото дефолтное K24 или недоступно, отправляем текстовое сообщение
        message = format_telegram_message(news)
        await bot.send_message(
            chat_id=chat_id,
            text=message,
            parse_mode='HTML',
            disable_web_page_preview=True
        )
        
        if has_default_k24:
            logger.info(f"📄 Отправлено БЕЗ фото (дефолтное K24): {news['title'][:50]}...")
        elif not has_photo:
            logger.info(f"📄 Отправлено БЕЗ фото (нет фото): {news['title'][:50]}...")
        else:
            logger.info(f"📄 Отправлено БЕЗ фото (фото недоступно): {news['title'][:50]}...")
        
        return True
        
    except TelegramError as e:
        logger.error(f"Ошибка отправки в Telegram: {e}")
        return False
    except Exception as e:
        logger.error(f"Неизвестная ошибка: {e}", exc_info=True)
        return False

async def check_and_send_news(bot, conn):
    """Проверка и отправка новых новостей"""
    cursor = conn.cursor()
    
    # Получаем все свежие новости
    fresh_news = get_all_fresh_news()
    
    if not fresh_news:
        logger.info("Нет свежих новостей для отправки")
        return 0
    
    logger.info(f"Найдено {len(fresh_news)} свежих новостей для обработки")
    
    sent_count = 0
    failed_count = 0
    
    for news_item in fresh_news:
        try:
            # Парсим полную новость
            full_news = parse_full_news(news_item['link'], news_item.get('photo_url'))
            if not full_news:
                logger.warning(f"Не удалось распарсить новость: {news_item['title'][:50]}...")
                continue
            
            # Генерируем УСТОЙЧИВЫЙ хеш из нормализованного текста
            content_hash = generate_content_hash(
                full_news['title'] or news_item['title'],
                full_news.get('raw_content', '')
            )
            
            # Собираем полные данные
            news = {
                'title': full_news['title'] or news_item['title'],
                'link': news_item['link'],
                'pub_date': full_news['full_date'] or news_item['pub_date'],
                'content': full_news.get('content', ''),
                'photo_url': full_news.get('photo_url'),
                'has_default_k24': full_news.get('has_default_k24', False),
                'category': news_item.get('category', ''),
                'content_hash': content_hash
            }
            
            # УСИЛЕННАЯ ПРОВЕРКА ДУБЛИКАТОВ
            
            # 1. Проверка по хешу
            cursor.execute(
                'SELECT id, link FROM posted_news WHERE content_hash = ?',
                (news['content_hash'],)
            )
            hash_result = cursor.fetchone()
            
            # 2. Проверка по ссылке
            cursor.execute(
                'SELECT id FROM posted_news WHERE link = ?',
                (news['link'],)
            )
            link_result = cursor.fetchone()
            
            # 3. Дополнительная проверка по заголовку и дате (на случай если форматирование сильно меняется)
            cursor.execute(
                'SELECT id FROM posted_news WHERE title LIKE ? AND pub_date = ?',
                (f"%{news['title'][:50]}%", news['pub_date'])
            )
            title_result = cursor.fetchone()
            
            # Если есть любая из этих проверок - новость уже была отправлена
            if hash_result or link_result or title_result:
                if hash_result:
                    logger.debug(f"Новость уже в базе (по хешу): {news['title'][:50]}...")
                elif link_result:
                    logger.debug(f"Новость уже в базе (по ссылке): {news['title'][:50]}...")
                elif title_result:
                    logger.debug(f"Новость уже в базе (по заголовку и дате): {news['title'][:50]}...")
                continue
            
            # Отправляем новость
            logger.info(f"Отправка новости {sent_count + 1}/{len(fresh_news)}: {news['title'][:50]}...")
            logger.info(f"Дефолтное K24? {news['has_default_k24']}")
            
            success = await send_telegram_news(bot, Config.TELEGRAM_CHANNEL_ID, news)
            
            if success:
                try:
                    cursor.execute('''
                        INSERT INTO posted_news (title, link, pub_date, content_hash, photo_url, has_default_k24_image)
                        VALUES (?, ?, ?, ?, ?, ?)
                    ''', (
                        news['title'], 
                        news['link'], 
                        news['pub_date'], 
                        news['content_hash'], 
                        news.get('photo_url'),
                        news['has_default_k24']
                    ))
                    
                    conn.commit()
                    sent_count += 1
                    
                    if news['has_default_k24']:
                        logger.info(f"✅ Успешно отправлено БЕЗ фото (дефолтное K24): {news['title'][:50]}...")
                    elif news.get('photo_url'):
                        logger.info(f"🖼️ Успешно отправлено С ФОТО: {news['title'][:50]}...")
                    else:
                        logger.info(f"✅ Успешно отправлено БЕЗ фото: {news['title'][:50]}...")
                    
                except sqlite3.IntegrityError as e:
                    if "UNIQUE constraint failed" in str(e):
                        logger.warning(f"Новость уже существует в базе (дубликат): {news['title'][:50]}...")
                    else:
                        logger.error(f"Ошибка базы данных: {e}")
                except Exception as db_error:
                    logger.error(f"Ошибка сохранения в базу: {db_error}")
                
                # Пауза между отправками
                if sent_count < len(fresh_news):
                    await asyncio.sleep(Config.SEND_DELAY)
            else:
                failed_count += 1
                logger.error(f"❌ Не удалось отправить: {news['title'][:50]}...")
                
            # Ограничиваем количество отправляемых новостей за раз
            if sent_count >= Config.MAX_NEWS_TO_SEND:
                logger.info(f"Достигнут лимит в {Config.MAX_NEWS_TO_SEND} новостей за проверку")
                break
                
        except Exception as e:
            logger.error(f"Ошибка обработки новости: {e}", exc_info=True)
            failed_count += 1
            continue
    
    if sent_count > 0:
        logger.info(f"✅ Отправлено {sent_count} новых новостей")
    if failed_count > 0:
        logger.warning(f"⚠️ Не удалось отправить {failed_count} новостей")
    
    return sent_count

def cleanup_old_records(conn, days=7):
    """Очистка старых записей"""
    cursor = conn.cursor()
    cutoff = (datetime.now() - timedelta(days=days)).isoformat()
    
    cursor.execute('DELETE FROM posted_news WHERE posted_at < ?', (cutoff,))
    deleted = cursor.rowcount
    conn.commit()
    
    if deleted:
        logger.info(f"Удалено {deleted} старых записей")

async def test_default_image_detection():
    """Тестирование определения дефолтных изображений"""
    print("\n" + "="*50)
    print("ТЕСТ ОПРЕДЕЛЕНИЯ ДЕФОЛТНЫХ ИЗОБРАЖЕНИЙ K24")
    print("="*50)
    
    test_images = [
        "/sites/default/files/styles/preview/public/default_images/default_k24.jpg.webp?itok=4xtnfz67",
        "https://katun24.ru/sites/default/files/styles/preview/public/default_images/default_k24.jpg.webp",
        "https://katun24.ru/sites/default/files/styles/preview/public/2026-01/real-news-photo.jpg",
        "https://katun24.ru/assets/images/logo.png",
        "/sites/default/files/styles/preview/public/default_images/default-k24.jpg",
    ]
    
    for img_url in test_images:
        is_default = is_default_k24_image(img_url)
        status = "ДЕФОЛТНОЕ K24 ❌" if is_default else "РЕАЛЬНОЕ ✅"
        print(f"{status}: {img_url}")

async def test_photo_parsing():
    """Тестирование парсинга фотографий"""
    print("\n" + "="*50)
    print("ТЕСТ ПАРСИНГА ФОТОГРАФИЙ")
    print("="*50)
    
    # Получаем первую новость
    fresh_news = get_all_fresh_news()
    if fresh_news:
        for i in range(min(3, len(fresh_news))):
            news_item = fresh_news[i]
            print(f"\n--- Новость {i+1} ---")
            print(f"Заголовок: {news_item['title'][:50]}...")
            print(f"Фото на главной: {news_item.get('photo_url', 'Нет фото')[:100]}...")
            
            # Парсим полную новость
            full_news = parse_full_news(news_item['link'], news_item.get('photo_url'))
            if full_news:
                photo_url = full_news.get('photo_url', 'Нет фото')
                has_default_k24 = full_news.get('has_default_k24', False)
                
                if has_default_k24:
                    print("⚠️  Найдено дефолтное K24 изображение")
                    print("📄 Результат: БУДЕТ БЕЗ ФОТО")
                elif photo_url:
                    print(f"✅ Найдено фото: {photo_url[:100]}...")
                    print("🖼️ Результат: БУДЕТ С ФОТО")
                else:
                    print("❌ Фото не найдено")
                    print("📄 Результат: БУДЕТ БЕЗ ФОТО")
            else:
                print("❌ Не удалось распарсить новость")

async def test_text_formatting():
    """Тестирование форматирования текста"""
    print("\n" + "="*50)
    print("ТЕСТ ФОРМАТИРОВАНИЯ ТЕКСТА")
    print("="*50)
    
    # Тестовые данные
    test_content = [
        "Пятую ледовую переправу через реку Обь открыли по маршруту Быстрый Исток – Акутиха.",
        "Всего теперь на территории Алтайского края действуют пять переправ:",
        "• Каменский район: Камень-на-Оби – Островная",
        "• Шелаболихинский район: н.п. Шелаболиха – н.п. Иня",
        "• Усть-Пристанский район: н.п. Вяткино – н.п. Клепиково и с. Усть-Чарышская Пристань – с. Чеканиха",
        "",
        "ГУ МЧС региона напоминает: выезд и выход на лёд вне официально оборудованных ледовых переправ запрещен."
    ]
    
    formatted = format_content_with_lists(test_content)
    print("Тестовый контент:")
    print(formatted)
    print(f"\nДлина: {len(formatted)} символов")

async def test_hash_generation():
    """Тестирование генерации хеша"""
    print("\n" + "="*50)
    print("ТЕСТ ГЕНЕРАЦИИ ХЕША")
    print("="*50)
    
    test_cases = [
        {
            "title": "Тестовая новость",
            "content1": "Это текст с разным форматированием. Списки: • пункт 1 • пункт 2",
            "content2": "Это текст с разным форматированием.   Списки:   •   пункт 1   •   пункт 2   ",
            "content3": "Это ТЕКСТ с разным ФОРМАТИРОВАНИЕМ. Списки: • пункт 1 • пункт 2",
        }
    ]
    
    for test in test_cases:
        hash1 = generate_content_hash(test["title"], test["content1"])
        hash2 = generate_content_hash(test["title"], test["content2"])
        hash3 = generate_content_hash(test["title"], test["content3"])
        
        print(f"\nЗаголовок: {test['title']}")
        print(f"Хеш 1: {hash1}")
        print(f"Хеш 2: {hash2}")
        print(f"Хеш 3: {hash3}")
        print(f"Хеши 1 и 2 совпадают? {hash1 == hash2}")
        print(f"Хеши 1 и 3 совпадают? {hash1 == hash3}")

async def main():
    """Основная асинхронная функция"""
    logger.info("Запуск бота...")
    
    try:
        # Инициализация бота
        bot = Bot(token=Config.TELEGRAM_BOT_TOKEN)
        
        # Проверка подключения
        bot_info = await bot.get_me()
        logger.info(f"Бот @{bot_info.username} успешно подключен")
        
        # Настройка базы данных
        conn = setup_database()
        
        # Проверяем количество записей в БД
        cursor = conn.cursor()
        cursor.execute('SELECT COUNT(*) FROM posted_news')
        count = cursor.fetchone()[0]
        logger.info(f"В базе данных записей: {count}")
        
        # Проверка канала
        try:
            chat = await bot.get_chat(Config.TELEGRAM_CHANNEL_ID)
            logger.info(f"Канал: {chat.title}")
        except Exception as e:
            logger.error(f"Ошибка доступа к каналу: {e}")
            return
        
        # Тест генерации хеша
        await test_hash_generation()
        
        # Тест определения дефолтных изображений
        await test_default_image_detection()
        
        # Тест форматирования текста
        await test_text_formatting()
        
        # Тест парсинга фотографий
        await test_photo_parsing()
        
        # Тестовая отправка
        logger.info("\n" + "="*50)
        logger.info("ТЕСТОВЫЙ ЗАПУСК")
        logger.info("="*50)
        
        sent = await check_and_send_news(bot, conn)
        if sent > 0:
            logger.info(f"✅ Тест успешен: отправлено {sent} новостей!")
        else:
            logger.info("ℹ️ Тест: нет новых новостей для отправки")
        
        logger.info("\n" + "="*50)
        logger.info("ОСНОВНОЙ РЕЖИМ РАБОТЫ")
        logger.info("="*50)
        logger.info(f"Бот будет проверять новости каждые {Config.CHECK_INTERVAL} секунд")
        logger.info(f"Отправляется до {Config.MAX_NEWS_TO_SEND} новостей за проверку")
        logger.info("🖼️ Все новости будут отправлены С ФОТО")
        logger.info("📄 ТОЛЬКО новости с default_k24.jpg.webp будут БЕЗ ФОТО")
        logger.info("🔐 Улучшенная проверка дубликатов (хеш + ссылка + заголовок)")
        logger.info("📝 Текст сохраняет форматирование: списки, абзацы, заголовки")
        logger.info("🚫 Дата и ссылка не отображаются в сообщениях")
        
        check_count = 0
        
        while True:
            try:
                check_count += 1
                logger.info(f"\n🔍 Проверка #{check_count} в {datetime.now().strftime('%H:%M:%S')}")
                
                # Проверяем и отправляем новости
                sent = await check_and_send_news(bot, conn)
                
                if sent == 0:
                    logger.info("ℹ️ Нет новых новостей для отправки")
                else:
                    logger.info(f"✅ Отправлено {sent} новых новостей!")
                
                # Очистка раз в день
                if check_count % 288 == 0:
                    cleanup_old_records(conn)
                
                # Ожидание следующей проверки
                logger.info(f"⏳ Следующая проверка через {Config.CHECK_INTERVAL} секунд...")
                await asyncio.sleep(Config.CHECK_INTERVAL)
                
            except KeyboardInterrupt:
                logger.info("\n🛑 Бот остановлен пользователем")
                break
            except Exception as e:
                logger.error(f"💥 Критическая ошибка: {e}", exc_info=True)
                await asyncio.sleep(60)
        
        conn.close()
        logger.info("✅ Работа завершена")
        
    except Exception as e:
        logger.error(f"💥 Ошибка инициализации: {e}", exc_info=True)

def run_bot():
    """Запуск асинхронного бота"""
    asyncio.run(main())

if __name__ == '__main__':
    # Спрашиваем о сбросе базы
    if os.path.exists('news.db'):
        print("="*50)
        print("НАСТРОЙКА БОТА")
        print("="*50)
        
        conn = sqlite3.connect('news.db')
        cursor = conn.cursor()
        cursor.execute('SELECT COUNT(*) FROM posted_news')
        count = cursor.fetchone()[0]
        conn.close()
        
        print(f"📊 Найдена база данных с {count} записями")
        print("📰 Бот будет отправлять новые новости (до 5 за раз)")
        print("🖼️ ВСЕ новости будут отправлены С ФОТО")
        print("📄 ТОЛЬКО новости с default_k24.jpg.webp будут БЕЗ ФОТО")
        print("🔐 Улучшенная проверка дубликатов (хеш + ссылка + заголовок)")
        print("📝 Текст сохраняет форматирование: списки, абзацы, заголовки")
        print("🚫 Дата и ссылка НЕ будут отображаться в сообщениях")
        
        if count > 0:
            choice = input("🗑️  Очистить базу и начать заново? (y/n): ")
            if choice.lower() == 'y':
                os.remove('news.db')
                print("✅ База данных удалена")
    
    run_bot()