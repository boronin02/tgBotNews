# reset_database.py
import sqlite3
import os
import logging

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

def reset_database():
    """Полный сброс базы данных"""
    if os.path.exists('news.db'):
        os.remove('news.db')
        logger.info("База данных удалена")
    else:
        logger.info("База данных не существует")
    
    # Создаем новую базу с правильной структурой
    conn = sqlite3.connect('news.db')
    cursor = conn.cursor()
    
    cursor.execute('''
        CREATE TABLE posted_news (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT,
            link TEXT UNIQUE,
            pub_date TEXT,
            content_hash TEXT,
            photo_url TEXT,
            posted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    
    cursor.execute('CREATE INDEX idx_link ON posted_news(link)')
    cursor.execute('CREATE INDEX idx_hash ON posted_news(content_hash)')
    
    conn.commit()
    conn.close()
    
    logger.info("Создана новая база данных с правильной структурой")

def check_database():
    """Проверка структуры базы данных"""
    if not os.path.exists('news.db'):
        logger.info("База данных не существует")
        return
    
    conn = sqlite3.connect('news.db')
    cursor = conn.cursor()
    
    # Проверяем структуру
    cursor.execute("PRAGMA table_info(posted_news)")
    columns = cursor.fetchall()
    
    print("="*50)
    print("СТРУКТУРА БАЗЫ ДАННЫХ")
    print("="*50)
    for col in columns:
        print(f"{col[1]:15} {col[2]:10} {'NOT NULL' if col[3] else ''}")
    
    # Считаем записи
    cursor.execute('SELECT COUNT(*) FROM posted_news')
    count = cursor.fetchone()[0]
    print(f"\nВсего записей: {count}")
    
    if count > 0:
        cursor.execute('SELECT title, link, posted_at FROM posted_news ORDER BY posted_at DESC LIMIT 5')
        print("\nПоследние 5 записей:")
        for row in cursor.fetchall():
            print(f"- {row[0][:50]}...")
            print(f"  Ссылка: {row[1]}")
            print(f"  Дата: {row[2]}")
            print()
    
    conn.close()

def create_reset_flag():
    """Создание флага для сброса базы при следующем запуске"""
    with open('reset.db', 'w') as f:
        f.write('reset')
    logger.info("Создан флаг сброса базы данных")
    logger.info("База будет сброшена при следующем запуске бота")

if __name__ == '__main__':
    print("="*50)
    print("УПРАВЛЕНИЕ БАЗОЙ ДАННЫХ")
    print("="*50)
    print("1. Проверить структуру базы данных")
    print("2. Полностью сбросить базу данных")
    print("3. Создать флаг для сброса при следующем запуске")
    print("4. Выход")
    
    choice = input("\nВыберите действие (1-4): ")
    
    if choice == '1':
        check_database()
    elif choice == '2':
        reset_database()
    elif choice == '3':
        create_reset_flag()
    elif choice == '4':
        print("Выход")
    else:
        print("Неверный выбор")